"""Run from the checkout. Only --live contacts AWS or controls Compose."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared import eb_client

env = os.environ
BAD = {
    "bad-envelope": "ENVELOPE_INVALID",
    "unknown-type": "UNKNOWN_TYPE",
    "unknown-version": "UNKNOWN_VERSION",
    "retired-version": "VERSION_RETIRED",
    "schema-violation": "SCHEMA_VIOLATION",
    "oversize": "PAYLOAD_TOO_LARGE",
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def command(*args, profile=None):
    return subprocess.check_output(
        args,
        cwd=ROOT,
        text=True,
        env=dict(env, AWS_PROFILE=profile) if profile else None,
    ).strip()


def static(root=ROOT):
    for service in ("producer", "validator"):
        files = list((root / "services" / service).rglob("*.py"))
        check(files, f"missing {service}")
        for file in files:
            source = file.read_text()
            check(
                not re.search(r"\bconsumers\b", source), f"consumer reference in {file}"
            )
            if service == "producer":
                check(
                    not re.search(
                        r"domain[-_]bus|(?:billing|fraud|analytics|audit)[-_](?:queue|dlq|rule|arn)|arn:aws:sqs|services/consumers",
                        source,
                        re.IGNORECASE,
                    ),
                    f"routing reference in {file}",
                )
    iam = (root / "infra/iam.tf").read_text()
    policy = iam.split('data "aws_iam_policy_document" "producer" {')[1].split(
        "\n}", 1
    )[0]
    check(
        "".join(policy.split())
        == 'statement{actions=["events:PutEvents"]resources=[aws_cloudwatch_event_bus.ingress.arn]}',
        "producer policy must allow only ingress PutEvents",
    )
    check(
        "producer = data.aws_iam_policy_document.producer.json"
        in " ".join(iam.split()),
        "producer policy binding",
    )
    # Any other grant could widen the producer role, so the full list is pinned.
    grants = {}
    for file in (root / "infra").rglob("*.tf"):
        source = file.read_text()
        check(
            not re.search(r"\b(managed_policy_arns|inline_policy)\b", source),
            f"extra policy binding in {file}",
        )
        if file.name not in ("iam.tf", "compute.tf", "outputs.tf"):
            check("aws_iam_role.app" not in source, f"role used in {file}")
        for kind, name, block in re.findall(
            r'resource "(aws_iam_\w*(?:polic|attachment)\w*)" "(\w+)" \{(.*?)\n\}',
            source,
            re.DOTALL,
        ):
            grants[f"{kind}.{name}"] = " ".join(block.split())
    check(
        set(grants)
        == {
            "aws_iam_role_policy.app",
            "aws_iam_role_policy.host",
            "aws_iam_role_policy_attachment.ssm",
        },
        f"unexpected IAM grants {sorted(grants)}",
    )
    check(
        "role = aws_iam_role.app[each.key].name policy = local.policies[each.key]"
        in grants["aws_iam_role_policy.app"],
        "role policy binding",
    )
    for name in ("aws_iam_role_policy.host", "aws_iam_role_policy_attachment.ssm"):
        check("role = aws_iam_role.host.name" in grants[name], f"{name} binding")
    return "Producer and validator isolated, producer policy limited to ingress"


def wait_for(test):
    for _ in range(60):
        if test():
            return
        time.sleep(2)
    raise TimeoutError("Expected ledger or queue state did not arrive in 120s")


@contextmanager
def stopped(*names):
    workers = [name + "-worker" for name in names]
    try:
        command("docker", "compose", "stop", *workers)
        running = command(
            "docker", "compose", "ps", "--services", "--status", "running"
        ).splitlines()
        check(not set(workers).intersection(running), "worker still running")
        yield
    finally:
        command("docker", "compose", "start", *workers)


def send(*args, count=1):
    output = command(
        sys.executable, "-m", "services.producer", *args, profile="producer"
    )
    ids = re.findall(r"eventId=([\w.-]+)", output)
    check(len(ids) == len(set(ids)) == count, "unexpected producer IDs")
    return ids


def order(version="1.0"):
    return send("send", "--type", "order", "--version", version)[0]


def session(role):
    return boto3.Session(profile_name=role, region_name=env["AWS_REGION"])


DENIED = {"AccessDenied", "AccessDeniedException"}


def deny(role, operation, call):
    try:
        call()
    except eb_client.PutEventsError as exc:
        codes = {result.get("ErrorCode") for result in exc.results}
        check(
            operation == "PutEvents" and codes and codes <= DENIED,
            f"{role} {operation} failed without AccessDenied",
        )
        return f"{role} PutEvents: {exc.results}"
    except ClientError as exc:
        if exc.operation_name != operation or exc.response["Error"]["Code"] not in (
            "AccessDenied",
            "AccessDeniedException",
        ):
            raise
        return f"{role} {operation}: {exc.response['Error']['Message']}"
    raise ValueError(f"{role} {operation} did not return AccessDenied")


def matrix(role, client):
    # A wrong or weaker profile would be denied everything and look like a pass.
    arn = client("sts").get_caller_identity()["Arn"]
    check(
        re.search(rf":assumed-role/[\w+=,.@-]+?-{role}-role/", arn),
        f"expected the {role} role, got {arn}",
    )
    results = [f"{role} identity {arn}"]

    def probe(service, method, operation, **kwargs):
        fn = getattr(client(service), method)
        results.append(deny(role, operation, lambda: fn(**kwargs)))

    if role != "replay":
        buses = ["INGRESS_BUS_NAME", "DOMAIN_BUS_NAME"]
        if role == "producer":
            buses = buses[1:]
        elif role == "validator":
            buses = buses[:1]
        for bus in buses:
            entry = {
                "EventBusName": env[bus],
                "Source": "proof",
                "DetailType": "probe",
                "Detail": "{}",
            }
            results.append(
                deny(
                    role,
                    "PutEvents",
                    lambda entry=entry: eb_client.put_events(client("events"), [entry]),
                )
            )
    if role in ("producer", "fraud", "replay"):
        queue = "BILLING_QUEUE_URL" if role == "fraud" else "FRAUD_QUEUE_URL"
        probe(
            "sqs",
            "receive_message",
            "ReceiveMessage",
            QueueUrl=env[queue],
            VisibilityTimeout=0,
            WaitTimeSeconds=0,
        )
    if role == "producer":
        probe(
            "dynamodb",
            "get_item",
            "GetItem",
            TableName=env["EVENT_LEDGER_TABLE"],
            Key={"eventId": {"S": "probe"}, "stage": {"S": "INGESTED#orig"}},
        )
    if role == "validator":
        probe(
            "dynamodb",
            "put_item",
            "PutItem",
            TableName=env["SCHEMA_REGISTRY_TABLE"],
            Item={"eventType": {"S": "probe"}, "version": {"S": "0"}},
            ConditionExpression="attribute_exists(#k) AND attribute_not_exists(#k)",
            ExpressionAttributeNames={"#k": "eventType"},
        )
    if role == "fraud":
        for method, operation, field in (
            ("get_item", "GetItem", "Key"),
            ("put_item", "PutItem", "Item"),
        ):
            args = {field: {"key": {"S": "billing#probe#orig"}}}
            if field == "Item":
                args.update(
                    ConditionExpression="attribute_exists(#k) AND attribute_not_exists(#k)",
                    ExpressionAttributeNames={"#k": "key"},
                )
            probe(
                "dynamodb",
                method,
                operation,
                TableName=env["IDEMPOTENCY_TABLE"],
                **args,
            )
    return results


def permissions():
    results = []
    for role in (
        "producer",
        "validator",
        "fraud",
        "replay",
        "recovery",
        "schema-admin",
    ):
        results.extend(matrix(role, session(role).client))
    return "\n".join(results)


class Live:
    def __init__(self):
        self.table = (
            session("replay").resource("dynamodb").Table(env["EVENT_LEDGER_TABLE"])
        )
        self.sqs = session("recovery").client("sqs")
        self.names = {"billing", "fraud", "audit"}
        if env.get("ANALYTICS_QUEUE_URL"):
            self.names.add("analytics")

    def rows(self, key):
        page = self.table.query(
            KeyConditionExpression="#id = :id",
            ExpressionAttributeNames={"#id": "eventId"},
            ExpressionAttributeValues={":id": key},
            ConsistentRead=True,
        )
        check("LastEvaluatedKey" not in page, "unexpected history page for fresh event")
        return {row["stage"]: row for row in page["Items"]}

    def depth(self, name):
        attrs = self.sqs.get_queue_attributes(
            QueueUrl=env[name.upper() + "_QUEUE_URL"],
            AttributeNames=[
                "ApproximateNumberOfMessages",
                "ApproximateNumberOfMessagesNotVisible",
            ],
        )["Attributes"]
        return int(attrs["ApproximateNumberOfMessages"]) + int(
            attrs["ApproximateNumberOfMessagesNotVisible"]
        )

    def matches(self, key, names):
        rows = self.rows(key)
        actual = {k: v["status"] for k, v in rows.items() if k.startswith("CONSUMED#")}
        return (
            rows.get("PUBLISHED#orig", {}).get("status") == "PUBLISHED"
            and not any(k.startswith("REJECTED#") for k in rows)
            and actual == {f"CONSUMED#{name}#orig": "PROCESSED" for name in names}
        )

    def verify(self, expected):
        def ready():
            return all(self.matches(key, names) for key, names in expected.items())

        wait_for(ready)
        time.sleep(10)
        check(ready(), f"unexpected late delivery {list(expected)}")
        return ", ".join(
            f"{key} {'/'.join(sorted(names))}" for key, names in expected.items()
        )

    def analytics(self):
        check("analytics" in self.names, "analytics disabled")
        diff = command(
            "git", "diff", "--stat", env["BEFORE_ANALYTICS"], "--", "services"
        )
        check(not diff, diff)
        return self.verify({order(): self.names})

    def outage(self):
        with stopped("fraud"):
            before = self.depth("fraud")
            ids = send("send", "--type", "order", "--count", "5", count=5)
            wait_for(
                lambda: (
                    self.depth("fraud") >= before + 5
                    and all(self.matches(key, self.names - {"fraud"}) for key in ids)
                )
            )
            after = self.depth("fraud")
        return f"fraud depth {before} to {after}, " + self.verify(
            dict.fromkeys(ids, self.names)
        )

    def additive(self):
        key = order("1.1")
        detail = self.verify({key: self.names})
        raw = json.loads(self.rows(key)["INGESTED#orig"]["rawPayload"])["detail"]
        check(
            raw["meta"]["schemaVersion"] == "1.1" and raw["data"]["couponCode"],
            "missing additive field",
        )
        return detail

    def versions(self):
        first, second = order(), order("2.0")
        check(first != second, "duplicate ID")
        result = self.verify({first: self.names, second: self.names - {"billing"}})
        for key, version in ((first, "1.0"), (second, "2.0")):
            check(
                self.rows(key)["INGESTED#orig"]["schemaVersion"] == version,
                "wrong version",
            )
        return result

    def mixed(self):
        check(self.depth("quarantine") == 0, "proof 5 requires empty quarantine")
        good, bad = {}, {}
        for i, (scenario, code) in enumerate(BAD.items()):
            good[order("2.0" if i % 2 else "1.0")] = self.names - (
                {"billing"} if i % 2 else set()
            )
            bad[send("bad", "--scenario", scenario)[0]] = code
        check(len(set(good) | set(bad)) == 12, "reused event IDs")
        summary = self.verify(good)
        wait_for(lambda: self.depth("quarantine") == 6)
        messages = {}
        url = env["QUARANTINE_QUEUE_URL"]
        try:
            for _ in range(12):
                batch = self.sqs.receive_message(
                    QueueUrl=url,
                    MaxNumberOfMessages=10,
                    WaitTimeSeconds=2,
                    VisibilityTimeout=90,
                )
                for msg in batch.get("Messages", []):
                    messages[msg["MessageId"]] = msg
                if len(messages) >= 6:
                    break
            check(
                len(messages) == 6 and self.depth("quarantine") == 6,
                "expected six quarantine messages",
            )
            seen = set()
            for key, code in bad.items():
                rows = self.rows(key)
                stages = {
                    k
                    for k in rows
                    if k.startswith(("CONSUMED#", "PUBLISHED#", "REJECTED#"))
                }
                check(stages == {"REJECTED#orig"}, f"bad isolation {key} {stages}")
                row = rows["REJECTED#orig"]
                mid = row["quarantineMessageId"]
                body = json.loads(messages[mid]["Body"])
                check(
                    row["status"] == "REJECTED"
                    and row["errorCode"] == body["errorCode"] == code
                    and body["ledgerEventId"] == key,
                    f"wrong rejection {key}",
                )
                seen.add(mid)
            check(seen == messages.keys(), "unmatched quarantine messages")
        finally:
            for msg in messages.values():
                self.sqs.change_message_visibility(
                    QueueUrl=url,
                    ReceiptHandle=msg["ReceiptHandle"],
                    VisibilityTimeout=0,
                )
        print(bad)
        check(
            input("Verified alert emails for all six IDs above? Type yes: ") == "yes",
            "email delivery unconfirmed",
        )
        return f"{summary}, six rejections and six messages {bad}, alerts confirmed"

    def replay(self):
        key = order()
        self.verify({key: self.names})
        others = self.names - {"fraud"}
        with stopped(*sorted(others)):
            check(all(self.depth(n) == 0 for n in others), "other queues must be empty")
            before = self.rows(key)
            output = command(
                sys.executable,
                "-m",
                "tools.replay_cli",
                "b",
                "--consumer",
                "fraud",
                "--event-id",
                key,
                "--yes",
                profile="replay",
            )
            run = re.search(r" (rpl-[\w.-]+) requested", output)[1]
            stage = f"CONSUMED#fraud#{run}"
            wait_for(lambda: self.rows(key).get(stage, {}).get("status") == "PROCESSED")
            for _ in range(12):
                time.sleep(5)
                check(
                    all(self.depth(n) == 0 for n in others),
                    "another queue received messages",
                )
        after = self.rows(key)
        check(
            after.keys() - before.keys() == {stage, "REPLAY#" + run}
            and all(after.get(k) == v for k, v in before.items())
            and after[stage]["status"] == "PROCESSED",
            "unexpected replay rows",
        )
        return f"{key} {stage}, other queues empty for 60s"


ASSISTED = """Proof 1, before enabling analytics on the dev host:
export BEFORE_ANALYTICS=$(git rev-parse HEAD)
On the workstation in infra/ with TF_VAR_alert_email set:
terraform apply -var enable_analytics_consumer=true
terraform output -raw env_file
terraform output -raw aws_config
On the dev host paste the two outputs into the respective files:
sudoedit /etc/eventmesh/env
sudo chmod 0644 /etc/eventmesh/env
vi /home/ec2-user/.aws/config
set -a && . /etc/eventmesh/env && set +a
docker compose --profile demo up -d --force-recreate
git diff --stat "$BEFORE_ANALYTICS" -- services
Run the live checks in this shell after the workers are healthy.

Proof 6, optional additional instances. Keep any existing demo variables set.
On the workstation in infra/ set TF_VAR_key_name and TF_VAR_ssh_cidr for restricted SSH:
terraform apply -var enable_multi_ec2_demo=true
terraform output -json role_arns | jq -r .producer
On each demo host use the same checkout and Python environment as the dev host:
unset AWS_PROFILE AWS_DEFAULT_PROFILE
set -a && . /etc/eventmesh/env && set +a
aws sts get-caller-identity --region "$AWS_REGION"
On the producer instance:
PYTHONPATH=tests .venv/bin/python -c 'import verify_loose_coupling as v; print(v.matrix("producer",v.session(None).client))'
On the fraud instance set PRODUCER_ARN to the producer output above:
PYTHONPATH=tests .venv/bin/python -c 'import verify_loose_coupling as v; print(v.matrix("fraud",v.session(None).client))'
aws sts assume-role --role-arn "$PRODUCER_ARN" --role-session-name denied --query AssumedRoleUser.Arn
Verify the instance identities and record every denial including AssumeRole separately.
"""


def main(live=False, root=ROOT):
    results = {str(i): ("NOT RUN", "") for i in range(1, 9)}
    failed = False

    def record(number, fn):
        nonlocal failed
        try:
            results[number] = ("PASS", fn())
        except (
            BotoCoreError,
            ClientError,
            OSError,
            ValueError,
            LookupError,
            TypeError,
            EOFError,
            subprocess.SubprocessError,
        ) as exc:
            failed = True
            results[number] = ("FAIL", f"{type(exc).__name__} {exc}")

    record("7", lambda: static(root))
    record(
        "Structure",
        lambda: command(
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-m",
            "not live",
            "tests/test_core_infra.py",
            "tests/test_compute.py",
            "tests/test_patterns_offline.py",
        ).splitlines()[-1],
    )
    if live and not failed:
        print(ASSISTED)
        try:
            lab = Live()
        except (
            BotoCoreError,
            ClientError,
            OSError,
            ValueError,
            LookupError,
            TypeError,
            EOFError,
            subprocess.SubprocessError,
        ) as exc:
            results["Setup"] = ("FAIL", str(exc))
            failed = True
        else:
            if "analytics" in lab.names and env.get("BEFORE_ANALYTICS"):
                record("1", lab.analytics)
            for n, fn in enumerate(
                (lab.outage, lab.additive, lab.versions, lab.mixed), 2
            ):
                record(str(n), fn)
            record("6 profiles", permissions)
            results["6"] = ("NOT RUN", "Multi-EC2 requires separate operator evidence")
            record("8", lab.replay)
    mode = "Live" if live else "Offline"
    today = date.today().isoformat()
    lines = [f"# {mode} evidence — {today}", "", "Proof | Result", "--- | ---"]
    lines.extend(f"{n} | {status}" for n, (status, _) in results.items())
    lines.extend(
        f"\n## {n}\n\n{detail}" for n, (_, detail) in results.items() if detail
    )
    report = "\n".join(lines) + "\n"
    print(report)
    path = root / "docs/evidence" / f"{today}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as file:
        file.write(report + "\n")
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    sys.exit(main(parser.parse_args().live))
