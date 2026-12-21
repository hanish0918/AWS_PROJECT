from datetime import UTC, datetime

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from shared import ledger as l

NOW = datetime.fromisoformat("2026-12-21T15:30:00.123456+05:30")
TS = "2026-12-21T10:00:00.123Z"


@pytest.fixture
def table():
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="ap-south-1").create_table(
            TableName="ledger",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "eventId", "KeyType": "HASH"},
                {"AttributeName": "stage", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": k, "AttributeType": "S"} for k in ("eventId", "stage")
            ],
        )


def stage(name, **fields):
    return l.put_stage("e", name, "orig", NOW, 0, detail_type="order.created", **fields)


def test_stages():
    assert l.iso_timestamp(NOW.astimezone(UTC)) == TS
    assert l.ttl(NOW, 15) == {"expiresAt": int(NOW.timestamp()) + 1296000}
    assert l.idempotency_key("audit", "e", "r") == "audit#e#r"
    for name, status in [
        ("REPLAY", "REQUESTED"),
        ("RESUBMIT", "RESUBMITTED"),
        ("VALIDATED", "VALIDATED"),
        ("DUPLICATE", "DROPPED_DUPLICATE"),
    ]:
        item = stage(name, correlation_id="c")["Item"]
        suffix = f"#{int(NOW.timestamp() * 1000)}" if name == "DUPLICATE" else ""
        assert item == {
            "stage": name + "#orig" + suffix,
            "eventId": "e",
            "ts": TS,
            "runId": "orig",
            "detailType": "order.created",
            "correlationId": "c",
            "status": status,
        }
    for bad in ("", "bad#", {}, "x" * 129):
        with pytest.raises(ValueError):
            l.ledger_key(bad, "INGESTED")
        with pytest.raises(ValueError):
            l.idempotency_key("audit", "e", bad)


def test_puts(table):
    body = "é" * (120 * 1024)
    table.put_item(**stage("INGESTED", rawPayload=body))
    assert (
        table.get_item(Key=l.ledger_key("e", "INGESTED"))["Item"]["rawPayload"] == body
    )
    table.put_item(**stage("INGESTED", rawPayload=body + "!", correlation_id="bad#"))
    row = table.get_item(Key=l.ledger_key("e", "INGESTED"))["Item"]
    assert (
        row["rawPayloadOmitted"]
        and "rawPayload" not in row
        and "correlationId" not in row
    )
    table.put_item(**stage("PUBLISHED"))
    with pytest.raises(ClientError, match="ConditionalCheckFailed"):
        table.put_item(**stage("PUBLISHED"))


def test_resolve(table):
    table.put_item(**stage("REJECTED", errorCode="UNKNOWN_TYPE"))
    key = l.ledger_key("e", "REJECTED")
    row = table.get_item(Key=key)["Item"]
    assert row["failureStatus"] == "REJECTED" and row["failureTimestamp"] == TS
    table.update_item(**l.resolve_original(key, "rsb"))
    row = table.get_item(Key=key)["Item"]
    assert row["resolvedByRun"] == "rsb" and row["status"] == "REJECTED"
    assert "failureStatus" not in row and "failureTimestamp" not in row
    with pytest.raises(ClientError, match="ConditionalCheckFailed"):
        table.update_item(**l.resolve_original(key, "later"))


def test_failures(table):
    key = l.ledger_key("e", "CONSUMED", "r", consumer="audit")
    assert key["stage"] == "CONSUMED#audit#r"
    for n in range(1, 8):
        table.update_item(**l.mark_failed(key, TS, n, str(n), runId="r"))
    row = table.get_item(Key=key)["Item"]
    assert (
        row["failureTimestamp"] == TS
        and row["failureStatus"] == row["status"] == "FAILED"
    )
    assert row["attempts"] == row["receiveCount"] == 7
    assert sorted(a["error"] for a in row["attemptLog"]) == list("34567")
    table.update_item(**l.clear_failure(key, TS, result="ok"))
    done = table.get_item(Key=key)["Item"]
    assert done["status"] == "PROCESSED" and done["processedAt"] == TS
    assert "failureStatus" not in done and "failureTimestamp" not in done
    assert done["attemptLog"] == row["attemptLog"] and done["lastError"] == "7"
    with pytest.raises(ClientError, match="ConditionalCheckFailed"):
        table.update_item(**l.mark_failed(key, TS, 8, "late"))


def test_first_logged_failure_after_missed_delivery(table):
    key = l.ledger_key("e", "CONSUMED", consumer="audit")
    with pytest.raises(ClientError, match="ConditionalCheckFailed"):
        table.update_item(**l.mark_failed(key, TS, 2, "second"))
    table.update_item(**l.mark_failed(key, TS, 2, "second", initialize=True))
    assert table.get_item(Key=key)["Item"]["attemptLog"] == [
        {"ts": TS, "error": "second"}
    ]
