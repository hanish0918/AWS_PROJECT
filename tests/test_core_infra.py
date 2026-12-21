"""Offline checks for the Terraform declarations, without an AWS account."""

import json
import re
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra"
SOURCE = "\n".join(path.read_text() for path in INFRA.glob("*.tf"))


def block(header):
    body = SOURCE.split(header + " {", 1)[1].split("\n}", 1)[0]
    return " ".join(body.split())


def test_buses_and_archive():
    for bus in ("ingress", "domain"):
        assert f'"${{var.name_prefix}}-{bus}-bus"' in block(
            f'resource "aws_cloudwatch_event_bus" "{bus}"'
        )
    archive = block('resource "aws_cloudwatch_event_archive" "domain"')
    assert "event_source_arn = aws_cloudwatch_event_bus.domain.arn" in archive
    assert "retention_days = 7" in archive
    assert 'event_pattern = file("${path.module}/patterns/archive.json")' in archive


@pytest.mark.parametrize("queue", ["work", "dlq", "quarantine"])
def test_queue_settings(queue):
    body = block(f'resource "aws_sqs_queue" "{queue}"')
    assert "max_message_size = 1048576" in body
    assert "sqs_managed_sse_enabled = true" in body
    assert "visibility_timeout_seconds = 60" in body
    days = 4 if queue == "work" else 14
    assert f"message_retention_seconds = {days * 86400}" in body
    if queue == "work":
        assert 'receive_wait_time_seconds = each.key == "intake" ? 20 : 0' in body
        assert "deadLetterTargetArn = aws_sqs_queue.dlq[each.key].arn" in body
        assert "maxReceiveCount = each.value" in body
    else:
        assert "redrive_policy" not in body


def test_queue_membership_and_limits():
    source = " ".join(SOURCE.split())
    assert (
        "intake = 5 fraud = 3 billing = 3 audit = 3 }, local.analytics_queues" in source
    )
    assert "var.enable_analytics_consumer ? { analytics = 3 } : {}" in source
    assert "default = false" in block('variable "enable_analytics_consumer"')
    assert 'concat(keys(local.receive_limits), ["eb-delivery"])' in source
    assert "for_each = local.receive_limits" in block('resource "aws_sqs_queue" "work"')
    assert "for_each = local.dlq_names" in block('resource "aws_sqs_queue" "dlq"')


def test_subscriptions():
    email = block('resource "aws_sns_topic_subscription" "email"')
    assert 'trimspace(var.alert_email) != ""' in block('variable "alert_email"')
    assert 'protocol = "email"' in email
    assert "endpoint = trimspace(var.alert_email)" in email
    assert "topic_arn = aws_sns_topic.ops.arn" in email
    audit = block('resource "aws_sns_topic_subscription" "audit"')
    assert "topic_arn = aws_sns_topic.audit.arn" in audit
    assert 'protocol = "sqs"' in audit
    assert 'endpoint = aws_sqs_queue.work["audit"].arn' in audit
    assert "raw_message_delivery = true" in audit


def test_queue_alarms():
    source = " ".join(SOURCE.split())
    assert "default = true" in block('variable "enable_alarms"')
    assert "for name, queue in aws_sqs_queue.dlq" in source
    assert "quarantine = aws_sqs_queue.quarantine.name" in source
    assert 'intake = aws_sqs_queue.work["intake"].name' in source
    alarm = block('resource "aws_cloudwatch_metric_alarm" "queue"')
    assert "var.enable_alarms ? local.monitored_queues : {}" in alarm
    assert (
        'each.key == "intake" ? "ApproximateAgeOfOldestMessage" : "ApproximateNumberOfMessagesVisible"'
        in alarm
    )
    assert 'threshold = each.key == "intake" ? 300 : 0' in alarm
    assert 'comparison_operator = "GreaterThanThreshold"' in alarm
    assert 'treat_missing_data = "notBreaching"' in alarm
    assert "alarm_actions = [aws_sns_topic.ops.arn]" in alarm


@pytest.mark.parametrize(
    "table, partition, sort",
    [
        ("registry", "eventType", "version"),
        ("ledger", "eventId", "stage"),
        ("idempotency", "key", None),
    ],
)
def test_tables(table, partition, sort):
    body = block(f'resource "aws_dynamodb_table" "{table}"')
    assert f'hash_key = "{partition}"' in body
    if sort:
        assert f'range_key = "{sort}"' in body
    assert 'billing_mode = "PAY_PER_REQUEST"' in body
    assert "server_side_encryption { enabled = true }" in body
    assert "deletion_protection_enabled = var.deletion_protection" in body
    assert ("point_in_time_recovery { enabled = true }" in body) == (
        table != "idempotency"
    )
    assert ('ttl { attribute_name = "expiresAt" enabled = true }' in body) == (
        table != "registry"
    )


def test_ledger_indexes():
    ledger = block('resource "aws_dynamodb_table" "ledger"')
    indexes = re.findall(
        r'global_secondary_index \{ name = "(.*?)" hash_key = "(.*?)" range_key = "(.*?)" projection_type = "INCLUDE" non_key_attributes = (\[.*?\]) \}',
        ledger,
    )
    assert {
        name: (pk, sk, set(json.loads(fields))) for name, pk, sk, fields in indexes
    } == {
        "correlation-index": (
            "correlationId",
            "ts",
            {"runId", "status", "detailType", "consumer", "errorCode", "attempts"},
        ),
        "eventtype-index": (
            "eventType",
            "ts",
            {"correlationId", "schemaVersion", "runId"},
        ),
        "failure-index": (
            "failureStatus",
            "failureTimestamp",
            {"runId", "correlationId", "errorCode", "consumer", "detailType"},
        ),
    }


def test_resource_outputs():
    for bus in ("ingress", "domain"):
        for field in ("name", "arn"):
            assert f"aws_cloudwatch_event_bus.{bus}.{field}" in block(
                f'output "{bus}_bus_{field}"'
            )
    for name, reference in {
        "domain_archive_arn": "aws_cloudwatch_event_archive.domain.arn",
        "ops_alert_topic_arn": "aws_sns_topic.ops.arn",
        "domain_audit_topic_arn": "aws_sns_topic.audit.arn",
        "schema_registry_table": "aws_dynamodb_table.registry.name",
        "event_ledger_table": "aws_dynamodb_table.ledger.name",
        "idempotency_table": "aws_dynamodb_table.idempotency.name",
    }.items():
        assert reference in block(f'output "{name}"')
    for name, resource in [("queues", "work"), ("dlqs", "dlq")]:
        body = block(f'output "{name}"')
        assert f"aws_sqs_queue.{resource}" in body
        assert "url = queue.url, arn = queue.arn" in body
    assert "aws_sqs_queue.quarantine" in block('output "queues"')


def test_routing_rules():
    source = " ".join(SOURCE.split())
    assert 'consumers = setsubtract(keys(local.receive_limits), ["intake"])' in source
    assert '{ ingress-catch-all = "intake" }' in source
    assert "for name in local.consumers : name => name" in source
    assert 'for name in local.consumers : "${name}-replay" => name' in source
    rule = block('resource "aws_cloudwatch_event_rule" "route"')
    assert "for_each = local.routes" in rule
    assert 'name = "${var.name_prefix}-${each.key}"' in rule
    assert (
        'each.value == "intake" ? aws_cloudwatch_event_bus.ingress.name : aws_cloudwatch_event_bus.domain.name'
        in rule
    )
    assert (
        'event_pattern = each.value == "intake" ? jsonencode({ account = [data.aws_caller_identity.current.account_id] }) '
        ': file("${path.module}/patterns/${replace(each.key, "-", "_")}.json")' in rule
    )


def test_routing_targets():
    target = block('resource "aws_cloudwatch_event_target" "route"')
    assert "for_each = aws_cloudwatch_event_rule.route" in target
    assert "event_bus_name = each.value.event_bus_name rule = each.value.name" in target
    assert (
        'local.routes[each.key] == "audit" ? aws_sns_topic.audit.arn : aws_sqs_queue.work[local.routes[each.key]].arn'
        in target
    )
    assert 'dead_letter_config { arn = aws_sqs_queue.dlq["eb-delivery"].arn }' in target
    assert "maximum_retry_attempts = 10" in target
    assert "maximum_event_age_in_seconds = 3600" in target


def test_routing_policies():
    assert (
        "for name, destination in local.routes : destination => aws_cloudwatch_event_rule.route[name].arn..."
        in " ".join(SOURCE.split())
    )
    work = block('resource "aws_sqs_queue_policy" "work"')
    delivery = block('resource "aws_sqs_queue_policy" "delivery"')
    audit = block('resource "aws_sns_topic_policy" "audit"')
    for policy in (work, delivery, audit):
        assert 'Effect = "Allow"' in policy
        assert 'Condition = { ArnEquals = { "aws:SourceArn" =' in policy
        assert '"*"' not in policy
    assert "for_each = aws_sqs_queue.work" in work
    assert 'each.key == "audit" ? "sns.amazonaws.com" : "events.amazonaws.com"' in work
    assert (
        'each.key == "audit" ? [aws_sns_topic.audit.arn] : local.rule_arns[each.key]'
        in work
    )
    assert 'Action = "sqs:SendMessage" Resource = each.value.arn' in work
    for policy in (delivery, audit):
        assert 'Principal = { Service = "events.amazonaws.com" }' in policy
    assert (
        'Action = "sqs:SendMessage" Resource = aws_sqs_queue.dlq["eb-delivery"].arn'
        in delivery
    )
    assert "values(aws_cloudwatch_event_rule.route)[*].arn" in delivery
    assert 'Action = "sns:Publish" Resource = aws_sns_topic.audit.arn' in audit
    assert '"aws:SourceArn" = local.rule_arns["audit"]' in audit
