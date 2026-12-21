"""Offline policy checks and container configuration, with no daemon or AWS calls."""

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"
IAM = (INFRA / "iam.tf").read_text()


def policy(name):
    body = IAM.split(f'data "aws_iam_policy_document" "{name}" {{')[1].split("\n}")[0]
    return " ".join(body.split())


def test_iam_exceptions():
    documented = (INFRA / "IAM_EXCEPTIONS.md").read_text()
    found = []
    for path in INFRA.glob("*.tf"):
        lines = path.read_text().splitlines()
        for i, line in enumerate(lines):
            if not re.search(
                r'["][^"]*\*|AmazonSSMManagedInstanceCore', line.replace("[*]", "")
            ):
                continue
            reason = lines[i - 1].partition("# iam-exception: ")[2]
            assert reason and reason in documented, line
            found.append(line.strip().split(" = ")[-1])
    assert sorted(found) == sorted(
        [
            '["${each.key}#*"]',
            '["*"]',
            '"arn:aws:events:${var.aws_region}:${data.aws_caller_identity.current.account_id}:replay/*"',
            '"arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"',
        ]
    )
    assert "TestEventPattern" not in IAM


def test_trust_and_host():
    assert 'toset(["producer", "fraud"]) : toset([])' in IAM
    assert "identifiers = [aws_iam_role.host.arn]" in policy("trust")
    assert "contains(local.demo_roles, each.key)" in policy("trust")
    assert 'identifiers = ["ec2.amazonaws.com"]' in policy("ec2")
    assert (
        policy("host")
        == 'statement { actions = ["sts:AssumeRole"] resources = [for role in aws_iam_role.app : role.arn] }'
    )


def test_worker_boundaries():
    assert (
        policy("producer")
        == 'statement { actions = ["events:PutEvents"] resources = [aws_cloudwatch_event_bus.ingress.arn] }'
    )
    validator = policy("validator")
    assert 'aws_sqs_queue.work["intake"].arn' in validator
    assert (
        '["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem"] resources = [local.ledger]'
        in validator
    )
    assert (
        '["events:PutEvents"] resources = [aws_cloudwatch_event_bus.domain.arn]'
        in validator
    )
    assert '["sqs:SendMessage"] resources = [aws_sqs_queue.quarantine.arn]' in validator
    assert '["sns:Publish"] resources = [aws_sns_topic.ops.arn]' in validator
    assert (
        '["dynamodb:GetItem", "dynamodb:Query"] resources = [aws_dynamodb_table.registry.arn]'
        in validator
    )
    consumer = policy("consumer")
    assert "for_each = local.consumers" in consumer
    assert (
        "local.worker_actions resources = [aws_sqs_queue.work[each.key].arn]"
        in consumer
    )
    assert (
        '["dynamodb:GetItem", "dynamodb:PutItem"] resources = [aws_dynamodb_table.idempotency.arn]'
        in consumer
    )
    assert (
        'test = "ForAllValues:StringLike" variable = "dynamodb:LeadingKeys"' in consumer
    )
    assert 'values = ["${each.key}#*"]' in consumer
    assert (
        '["dynamodb:PutItem", "dynamodb:UpdateItem"] resources = [local.ledger]'
        in consumer
    )
    assert consumer.count("statement {") == 3
    assert "events:" not in consumer


def test_tool_permissions():
    replay = policy("replay")
    for index in ("correlation", "eventtype", "failure"):
        assert f"/index/{index}-index" in replay
    assert "UpdateItem" not in replay
    assert (
        '["events:StartReplay"] resources = [aws_cloudwatch_event_archive.domain.arn, aws_cloudwatch_event_bus.domain.arn, local.replay_arn]'
        in replay
    )
    assert '["events:ListReplays"]' in replay
    recovery = policy("recovery")
    assert (
        '["sqs:SendMessage", "sqs:GetQueueAttributes"] resources = values(aws_sqs_queue.work)[*].arn'
        in recovery
    )
    assert (
        '"sqs:CancelMessageMoveTask"] resources = values(aws_sqs_queue.dlq)[*].arn'
        in recovery
    )
    assert "events:" not in recovery
    assert (
        policy("schema_admin")
        == 'statement { actions = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"] resources = [aws_dynamodb_table.registry.arn] }'
    )


def test_host():
    compute = " ".join((INFRA / "compute.tf").read_text().split())
    for setting in (
        'instance_type = "t3.micro"',
        'http_tokens = "required"',
        'http_endpoint = "enabled"',
        "http_put_response_hop_limit = 2",
        'volume_size = 20 volume_type = "gp3" encrypted = true',
        'var.ssh_cidr != "" && var.key_name != "" ? [var.ssh_cidr] : []',
        'setunion(toset(["dev-host"]), local.demo_roles)',
        'each.key == "dev-host" ? local.aws_config : ""',
    ):
        assert setting in compute
    script = (INFRA / "templates/user_data.sh.tftpl").read_text()
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    for command in (
        "docker-compose",
        "docker-buildx",
        "dnf install -y docker git",
        "bs=1M count=2048",
        "swapon /swapfile",
        "chmod 0644 /etc/eventmesh/env",
        "chown -R ec2-user:ec2-user /home/ec2-user/.aws",
    ):
        assert command in script


def test_compose():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "FROM python:3.12-slim" in dockerfile
    assert "-c constraints.txt" in dockerfile and "USER 1000" in dockerfile
    compose = (ROOT / "compose.yaml").read_text()
    assert "env_file: /etc/eventmesh/env" in compose
    config = subprocess.check_output(
        [
            "docker",
            "compose",
            "-f",
            "-",
            "--profile",
            "*",
            "config",
            "--format",
            "json",
        ],
        input=compose.replace("/etc/eventmesh/env", ".env.example"),
        text=True,
        cwd=ROOT,
    )
    services = json.loads(config)["services"]
    assert services["tools"]["profiles"] == ["tools"]
    assert services["analytics-worker"]["profiles"] == ["demo"]
    assert {k for k, v in services.items() if not v.get("profiles")} == {
        "validator",
        "fraud-worker",
        "billing-worker",
        "audit-worker",
    }
    for name, service in services.items():
        assert service["user"] == "1000" and service["read_only"]
        assert service["tmpfs"] == ["/tmp"]
        assert int(service["mem_limit"]) == 128 * 1024**2
        (mount,) = service["volumes"]
        assert mount["source"] == "/home/ec2-user/.aws" and mount["read_only"]
        assert service["logging"]["options"] == {"max-file": "3", "max-size": "10m"}
        if name == "tools":
            continue
        role = name.removesuffix("-worker")
        assert service["environment"]["AWS_PROFILE"] == role
        assert service["restart"] == "unless-stopped"
        assert service["stop_grace_period"] == "40s"
        assert "/tmp/healthy" in service["healthcheck"]["test"][-1]
        if name.endswith("-worker"):
            assert service["environment"]["CONSUMER_NAME"] == role
            assert f"{role.upper()}_QUEUE_URL:?" in service["command"][-1]
            assert service["command"][-1].endswith(f"services.consumers.{role}_worker")
