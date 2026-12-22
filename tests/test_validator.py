import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from click.testing import CliRunner
from moto import mock_aws

from services.producer.__main__ import cli
from services.validator import worker
from shared import eb_client
from shared.config import Config
from shared.constants import MAX_EVENT_BYTES
from shared.unwrap_event import event_json

ID = "12345678-1234-1234-1234-123456789abc"
ORIGIN = {"recoveryOrigin": {"StringValue": "resubmit_quarantine"}}
OUTAGE = EndpointConnectionError(endpoint_url="offline")


@pytest.fixture
def raw():
    return {
        "id": "bridge",
        "source": "acme.orders",
        "detail-type": "order.created",
        "detail": {
            "meta": {
                "eventId": ID,
                "correlationId": "trace",
                "causationId": None,
                "producer": "shop",
                "producedAt": "2026-12-21",
                "schemaVersion": "1.0",
            },
            "data": {
                "orderId": "private",
                "customerId": "李",
                "amount": 12,
                "currency": "INR",
                "region": "IN",
                "customerTier": "gold",
                "items": [{"sku": "x", "quantity": 1}],
            },
        },
    }


def message(raw, attrs=None, count=1):
    return {
        "Body": event_json(raw) if isinstance(raw, dict) else raw,
        "MessageId": "msg",
        "ReceiptHandle": "handle",
        "MessageAttributes": attrs or {},
        "Attributes": {"ApproximateReceiveCount": str(count)},
    }


@pytest.fixture
def v():
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="ap-south-1")

        def table(name, pk, sk):
            return db.create_table(
                TableName=name,
                BillingMode="PAY_PER_REQUEST",
                KeySchema=[
                    {"AttributeName": pk, "KeyType": "HASH"},
                    {"AttributeName": sk, "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": k, "AttributeType": "S"} for k in (pk, sk)
                ],
            )

        registry = table("registry", "eventType", "version")
        ledger = table("ledger", "eventId", "stage")
        for version, status in [
            ("1.0", "ACTIVE"),
            ("0.9", "RETIRED"),
            ("1.1", "DEPRECATED"),
        ]:
            registry.put_item(
                Item={
                    "eventType": "order.created",
                    "version": version,
                    "status": status,
                    "schema": Path(f"schemas/order.created/{version}.json").read_text(),
                    "checksum": "sum",
                }
            )
        cfg = Config(
            "ap-south-1",
            {
                "INTAKE_QUEUE_URL": "in",
                "QUARANTINE_QUEUE_URL": "bad",
                "OPS_ALERT_TOPIC_ARN": "topic",
                "DOMAIN_BUS_NAME": "bus",
            },
            90,
            "INFO",
            False,
        )
        validator = worker.Validator(cfg, registry, ledger, Mock(), Mock(), Mock())
        validator.events.put_events.return_value = {
            "FailedEntryCount": 0,
            "Entries": [{"EventId": "domain"}],
        }
        validator.sqs.send_message.return_value = {"MessageId": "quarantine-id"}
        yield validator


def rows(v):
    return {r["stage"]: r for r in v.ledger.scan()["Items"]}


def quarantine(v):
    args = v.sqs.send_message.call_args.kwargs
    assert args["QueueUrl"] == "bad"
    body = json.loads(args["MessageBody"])
    assert args["MessageAttributes"]["errorCode"]["StringValue"] == body["errorCode"]
    return body


def test_underflow_is_quarantined_before_validation(v, raw):
    body = event_json(raw).replace('"amount":12', '"amount":1e-999')
    v.process(message(body))
    assert quarantine(v)["errorCode"] == "ENVELOPE_INVALID"
    assert set(rows(v)) == {"REJECTED#orig"}
    v.events.put_events.assert_not_called()
    v.sqs.delete_message.assert_called_once()


@pytest.mark.parametrize("method", ["get_item", "query"])
def test_registry_reads_are_strongly_consistent(v, method):
    with patch.object(v.registry, method, wraps=getattr(v.registry, method)) as read:
        v.lookup("order.created", "9.9")
    assert read.call_args.kwargs.get("ConsistentRead") is True


def test_published_checksum_uses_exact_intake_body(v, raw):
    body = " " + event_json(raw) + "\n"
    v.process(message(body))
    items = rows(v)
    assert items["INGESTED#orig"]["rawPayload"] == body
    assert (
        items["PUBLISHED#orig"]["payloadSha256"]
        == hashlib.sha256(body.encode("utf-8")).hexdigest()
    )


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_publish(v, raw, version, capsys):
    raw["detail"]["meta"]["schemaVersion"] = version
    v.process(message(raw))
    v.events.put_events.assert_called_once_with(
        Entries=[
            {
                "Source": "acme.orders",
                "DetailType": "order.created",
                "Detail": event_json(raw["detail"]),
                "EventBusName": "bus",
            }
        ]
    )
    items = rows(v)
    assert set(items) == {"INGESTED#orig", "VALIDATED#orig", "PUBLISHED#orig"}
    assert items["INGESTED#orig"]["rawPayload"] == event_json(raw)
    assert items["VALIDATED#orig"]["deprecated"] is (version == "1.1")
    assert items["VALIDATED#orig"]["schemaChecksum"] == "sum"
    assert items["PUBLISHED#orig"]["domainEntryId"] == "domain"
    for stage, item in items.items():
        assert ("eventType" in item) == stage.startswith("INGESTED#")
        assert "failureStatus" not in item and "failureTimestamp" not in item
    v.sqs.delete_message.assert_called_once_with(QueueUrl="in", ReceiptHandle="handle")
    logs = capsys.readouterr().out
    assert ("WARNING" in logs) == (version == "1.1")
    assert "private" not in logs


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("producer", None, "ENVELOPE_INVALID"),
        ("detail-type", "other", "UNKNOWN_TYPE"),
        ("schemaVersion", "9.9", "UNKNOWN_VERSION"),
        ("schemaVersion", "0.9", "VERSION_RETIRED"),
        ("amount", -1, "SCHEMA_VIOLATION"),
        ("replayTarget", "billing", "ENVELOPE_INVALID"),
        ("replayId", "abc", "ENVELOPE_INVALID"),
        ("resubmitId", "abc", "ENVELOPE_INVALID"),
    ],
)
def test_contract_rejection(v, raw, field, value, code, capsys):
    target = (
        raw
        if field == "detail-type"
        else raw["detail"]["data" if field == "amount" else "meta"]
    )
    target[field] = value
    v.process(message(raw))
    body = quarantine(v)
    assert body["errorCode"] == code and body["originalBody"] == event_json(raw)
    assert body["originalBodyTruncated"] is False
    row = rows(v)["REJECTED#" + body["runId"]]
    assert row["failureStatus"] == "REJECTED" and row["failureTimestamp"]
    assert row["errorCode"] == code and row["errorDetail"] == body["errorDetail"]
    alert = v.sns.publish.call_args.kwargs
    assert alert["Subject"] == f"[event-mesh] Quarantined {code} {raw['detail-type']}"
    assert "private" not in alert["Message"] + capsys.readouterr().out
    v.sqs.delete_message.assert_called_once()
    v.events.put_events.assert_not_called()


@pytest.mark.parametrize("malformed", [True, False])
def test_oversize(v, raw, malformed):
    raw["detail"]["data"]["pad"] = "李" * 83000
    body = "李" * 83000 if malformed else event_json(raw)
    v.process(message(body))
    q = quarantine(v)
    assert q["errorCode"] == "PAYLOAD_TOO_LARGE" and q["originalBodyTruncated"]
    assert q["originalBody"] == body.encode()[:MAX_EVENT_BYTES].decode(errors="ignore")
    row = rows(v)["REJECTED#orig"]
    assert row["rawPayloadOmitted"] and "rawPayload" not in row
    v.sqs.delete_message.assert_called_once()


@pytest.mark.parametrize("field,value", [("eventId", {}), ("correlationId", "bad id")])
def test_unsafe_keys(v, raw, field, value):
    raw["detail"]["meta"][field] = value
    v.process(message(raw))
    row = rows(v)["REJECTED#orig"]
    assert row["eventId"] == quarantine(v)["ledgerEventId"] == "eb-bridge"
    assert "correlationId" not in row
    v.sqs.delete_message.assert_called_once()


def test_invalid_run(v, raw):
    raw["detail"]["meta"]["resubmitId"] = "bad#run"
    v.process(message(raw, ORIGIN))
    assert rows(v)["REJECTED#orig"]["errorCode"] == "ENVELOPE_INVALID"
    assert quarantine(v)["runId"] == "orig"


def test_duplicate_any_run(v, raw):
    v.ledger.put_item(
        Item={"eventId": ID, "stage": "PUBLISHED#older", "runId": "older"}
    )
    with patch.object(v.ledger, "query", wraps=v.ledger.query) as query:
        v.process(message(raw))
    assert query.call_args_list[0].kwargs["ConsistentRead"] is True
    items = rows(v)
    assert len(items) == 2 and any(k.startswith("DUPLICATE#orig#") for k in items)
    v.events.put_events.assert_not_called()
    v.sqs.send_message.assert_not_called()
    v.sns.publish.assert_not_called()
    v.sqs.delete_message.assert_called_once()


def test_resubmit_resolves_all_rejections(v, raw):
    raw["detail"]["data"]["amount"] = -1
    v.process(message(raw))
    raw["detail"]["meta"]["resubmitId"] = "first"
    v.process(message(raw, ORIGIN))
    raw["detail"]["meta"]["resubmitId"] = "fixed"
    raw["detail"]["data"]["amount"] = 10
    v.process(message(raw, ORIGIN))
    items = rows(v)
    assert "PUBLISHED#fixed" in items
    for run in ("orig", "first"):
        row = items["REJECTED#" + run]
        assert row["resolvedByRun"] == "fixed"
        assert "failureStatus" not in row and "failureTimestamp" not in row


def test_corrected_resubmit_resolves_unsafe_number(v, raw):
    # Put the unsafe amount before the IDs so parsing must continue past it.
    meta = raw["detail"]["meta"]
    raw["detail"] = {"data": raw["detail"]["data"], "meta": meta}
    meta["resubmitId"] = "first"
    body = event_json(raw).replace('"amount":12', '"amount":1e-999')
    v.process(message(body, ORIGIN))
    rejected = quarantine(v)
    assert rejected["errorCode"] == "ENVELOPE_INVALID"
    assert rejected["ledgerEventId"] == ID and rejected["runId"] == "first"
    row = rows(v)["REJECTED#first"]
    assert row["eventId"] == ID and row["correlationId"] == "trace"
    assert row["failureStatus"] == "REJECTED"

    meta["resubmitId"] = "fixed"
    v.process(message(raw, ORIGIN))
    items = rows(v)
    assert items["PUBLISHED#fixed"]["eventId"] == ID
    row = items["REJECTED#first"]
    assert row["resolvedByRun"] == "fixed"
    assert "failureStatus" not in row and "failureTimestamp" not in row


@pytest.mark.parametrize(
    "length,unsafe,code",
    [
        (257, False, "UNKNOWN_TYPE"),
        (257, True, "ENVELOPE_INVALID"),
        (241 * 1024, False, "PAYLOAD_TOO_LARGE"),
        (241 * 1024, True, "PAYLOAD_TOO_LARGE"),
        (None, False, "ENVELOPE_INVALID"),
    ],
)
def test_rejection_uses_unknown_detail_type(v, raw, length, unsafe, code):
    raw["detail-type"] = "x" * length if length else ["invalid"]
    raw["detail"]["meta"]["resubmitId"] = "retry"
    body = event_json(raw)
    if unsafe:
        body = body.replace('"amount":12', '"amount":1e309')
    v.process(message(body, ORIGIN))

    items = rows(v)
    row = items["REJECTED#retry"]
    assert row["eventId"] == ID and row["correlationId"] == "trace"
    assert row["detailType"] == "unknown" and row["errorCode"] == code
    if code == "UNKNOWN_TYPE":
        ingested = items["INGESTED#retry"]
        assert ingested["detailType"] == ingested["eventType"] == "unknown"
        assert ingested["rawPayload"] == body
    attributes = v.sqs.send_message.call_args.kwargs["MessageAttributes"]
    assert attributes["detailType"]["StringValue"] == "unknown"
    q = quarantine(v)
    assert q["ledgerEventId"] == ID and q["runId"] == "retry"
    assert q["originalBody"] == body.encode()[:MAX_EVENT_BYTES].decode()
    assert (
        v.sns.publish.call_args.kwargs["Subject"]
        == f"[event-mesh] Quarantined {code} unknown"
    )
    v.sqs.delete_message.assert_called_once()


def test_quarantine_keeps_205_kib_body_with_detail_type_last(v, raw):
    del raw["detail-type"]
    raw["detail-type"] = "x" * 257
    data = raw["detail"]["data"]
    data["pad"] = ""
    data["pad"] = "a" * (205 * 1024 - len(event_json(raw).encode()))
    body = event_json(raw)
    assert len(body.encode()) == 205 * 1024
    v.process(message(body))

    q = quarantine(v)
    assert q["errorCode"] == "UNKNOWN_TYPE"
    assert q["originalBodyTruncated"] is False
    assert q["originalBody"] == body


@pytest.mark.parametrize("over_limit", [False, True])
def test_quarantine_size_with_quotes_and_unicode(v, raw, over_limit):
    data = raw["detail"]["data"]
    data["amount"] = -1
    data["pad"] = '"李"' * 34000
    data["pad"] += "a" * (MAX_EVENT_BYTES - len(event_json(raw).encode()))
    body = event_json(raw)
    assert len(body.encode()) == 240 * 1024
    v.process(message(body + " " if over_limit else body))

    q = quarantine(v)
    assert q["originalBodyTruncated"] is over_limit
    assert q["originalBody"] == body
    sent = v.sqs.send_message.call_args.kwargs
    size = len(sent["MessageBody"].encode())
    for name, attr in sent["MessageAttributes"].items():
        size += (
            len(name.encode())
            + len(attr["DataType"].encode())
            + len(attr["StringValue"].encode())
        )
    assert size < 1024 * 1024


@pytest.mark.parametrize("bridge_id", ["x" * 257, {"nested": "value"}])
def test_ingested_envelope_fields_are_bounded(v, raw, bridge_id):
    raw["source"] = "s" * 257
    raw["id"] = bridge_id
    v.process(message(raw))
    ingested = rows(v)["INGESTED#orig"]
    assert ingested["ebId"] == ingested["source"] == "unknown"
    assert ingested["rawPayload"] == event_json(raw)
    assert quarantine(v)["errorCode"] == "ENVELOPE_INVALID"


def test_envelope_limit_counts_characters(v, raw):
    value = "李" * 256
    raw["detail-type"] = raw["source"] = raw["id"] = value
    v.process(message(raw))
    items = rows(v)
    ingested = items["INGESTED#orig"]
    assert ingested["ebId"] == ingested["source"] == ingested["eventType"] == value
    assert items["REJECTED#orig"]["detailType"] == value
    attributes = v.sqs.send_message.call_args.kwargs["MessageAttributes"]
    assert attributes["detailType"]["StringValue"] == value


def test_replace_ingested_and_retry_resolution(v, raw):
    raw["detail"]["data"]["amount"] = -1
    v.process(message(raw))
    raw["detail"]["data"]["amount"] = 5
    with patch.object(v.ledger, "update_item", side_effect=OUTAGE):
        v.process(message(raw))
    assert v.sqs.delete_message.call_count == 1
    assert rows(v)["INGESTED#orig"]["rawPayload"] == event_json(raw)
    v.process(message(raw))
    assert rows(v)["REJECTED#orig"]["resolvedByRun"] == "orig"
    v.events.put_events.assert_called_once()


@pytest.mark.parametrize("kind", ["order.created", "unknown.mapping"])
def test_wrong_or_unmapped_source_before_version(v, raw, kind):
    if kind != "order.created":
        v.registry.put_item(Item={"eventType": kind, "version": "1.0"})
    raw["detail-type"] = kind
    raw["source"] = "wrong"
    raw["detail"]["meta"]["schemaVersion"] = "9.9"
    v.process(message(raw))
    assert quarantine(v)["errorCode"] == "ENVELOPE_INVALID"


def test_quarantine_first_and_alert_best_effort(v, capsys):
    def send(**kwargs):
        assert not rows(v)
        return {"MessageId": "sent"}

    v.sqs.send_message.side_effect = send
    v.sns.publish.side_effect = OUTAGE
    v.process(message("broken"))
    assert rows(v)["REJECTED#orig"]["quarantineMessageId"] == "sent"
    assert "ERROR" in capsys.readouterr().out
    v.sqs.delete_message.assert_called_once()


def test_failed_quarantine(v):
    v.sqs.send_message.side_effect = OUTAGE
    v.process(message("broken"))
    assert not rows(v)
    v.sqs.delete_message.assert_not_called()
    v.sns.publish.assert_not_called()


def test_sorted_first_ten(v, raw):
    raw["detail"]["data"]["items"] = [{"sku": "x", "quantity": 0}] * 12
    v.process(message(raw))
    errors = quarantine(v)["errorDetail"]
    assert len(errors) == 10
    for i, error in enumerate(errors):
        assert f"items[{i}].quantity" in error


@pytest.mark.parametrize("count,delay", [(1, 5), (3, 20), (5, 60)])
def test_transient(v, raw, count, delay, capsys):
    v.ledger.query = Mock(
        side_effect=ClientError({"Error": {"Code": "ThrottlingException"}}, "Query")
    )
    v.process(message(raw, count=count))
    v.sqs.change_message_visibility.assert_called_once_with(
        QueueUrl="in", ReceiptHandle="handle", VisibilityTimeout=delay
    )
    assert "ERROR" in capsys.readouterr().out
    v.sqs.send_message.assert_not_called()
    v.sqs.delete_message.assert_not_called()


def test_publish_failure(v, raw):
    with patch.object(
        eb_client, "put_events", side_effect=eb_client.PutEventsError([{}])
    ):
        v.process(message(raw))
    assert "PUBLISHED#orig" not in rows(v)
    v.sqs.send_message.assert_not_called()
    v.sqs.delete_message.assert_not_called()
    v.sqs.change_message_visibility.assert_called_once()


@pytest.mark.parametrize("version,ttl", [("1.0", 60), ("9.9", 5)])
def test_cache(v, version, ttl):
    with (
        patch.object(worker, "monotonic", side_effect=[0, ttl - 1, ttl]),
        patch.object(v.registry, "get_item", wraps=v.registry.get_item) as get,
    ):
        for _ in range(3):
            v.lookup("order.created", version)
        assert get.call_count == 2


def test_poll_finishes_inflight(v, raw):
    stop = Mock(requested=False)
    v.sqs.receive_message.return_value = {"Messages": [message(raw), message(raw)]}

    def finish(**kwargs):
        stop.requested = True

    v.sqs.delete_message.side_effect = finish
    with patch.object(worker, "heartbeat") as beat:
        v.run(stop)
    beat.assert_called_once()
    v.sqs.receive_message.assert_called_once_with(
        QueueUrl="in",
        WaitTimeSeconds=20,
        MaxNumberOfMessages=10,
        AttributeNames=["ApproximateReceiveCount"],
        MessageAttributeNames=["All"],
    )
    v.sqs.delete_message.assert_called_once()


def test_bad_id_with_unusable_bridge_fallback(v, raw):
    raw["id"] = "a" * 128
    raw["detail"]["meta"]["eventId"] = None
    v.process(message(raw))
    assert rows(v)["REJECTED#orig"]["eventId"] == "sqs-msg"
    assert (
        v.sqs.send_message.call_args.kwargs["MessageAttributes"]["detailType"][
            "StringValue"
        ]
        == "order.created"
    )


def test_cache_discards_expired_unknown_types(v):
    with patch.object(worker, "monotonic", side_effect=[0, 6]):
        v.lookup("never.registered", "1.0")
        v.lookup("order.created", "1.0")
    assert len(v.cache) == 1


def test_publish_race_preserves_existing_row(v, raw):
    def concurrent_publish(**kwargs):
        v.ledger.put_item(
            Item={
                "eventId": ID,
                "stage": "PUBLISHED#orig",
                "runId": "orig",
                "domainEntryId": "earlier",
            }
        )
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "later"}]}

    v.events.put_events.side_effect = concurrent_publish
    v.process(message(raw))
    assert rows(v)["PUBLISHED#orig"]["domainEntryId"] == "earlier"
    v.sqs.delete_message.assert_called_once()


def test_entry_too_large_is_permanent(v, raw):
    with patch.object(eb_client, "put_events", side_effect=eb_client.EntryTooLarge):
        v.process(message(raw))
    assert quarantine(v)["errorCode"] == "PAYLOAD_TOO_LARGE"
    v.sqs.delete_message.assert_called_once()


def test_poll_and_visibility_errors_do_not_stop_worker(v, raw):
    stop = Mock(requested=False)
    v.sqs.receive_message.side_effect = [
        OUTAGE,
        {"Messages": [message(raw), message(raw)]},
    ]
    v.ledger.query = Mock(side_effect=OUTAGE)

    def fail(**kwargs):
        stop.requested = True
        raise OUTAGE

    v.sqs.change_message_visibility.side_effect = fail
    with patch.object(worker, "sleep"), patch.object(worker, "heartbeat") as beat:
        v.run(stop)
    assert beat.call_count == 2
    v.sqs.delete_message.assert_not_called()


def test_resolution_pages_and_handles_concurrent_cleanup(v):
    key = {"eventId": ID, "stage": "REJECTED#orig"}
    row = dict(key, failureStatus="REJECTED")
    v.ledger.query = Mock(
        side_effect=[{"Items": [row], "LastEvaluatedKey": key}, {"Items": []}]
    )
    v.resolve(ID, "fixed")
    assert v.ledger.query.call_args.kwargs["ExclusiveStartKey"] == key
    assert not rows(v)


def test_duplicate_does_not_resolve_later_rejection(v, raw):
    v.ledger.put_item(
        Item={
            "eventId": ID,
            "stage": "PUBLISHED#orig",
            "runId": "orig",
            "ts": "2026-01-01T00:00:00.000Z",
        }
    )
    v.ledger.put_item(
        Item={
            "eventId": ID,
            "stage": "REJECTED#later",
            "failureStatus": "REJECTED",
            "failureTimestamp": "2026-01-02T00:00:00.000Z",
        }
    )
    v.process(message(raw))
    assert rows(v)["REJECTED#later"]["failureStatus"] == "REJECTED"


@pytest.mark.parametrize(
    "scenario,code",
    [
        ("bad-envelope", "ENVELOPE_INVALID"),
        ("unknown-type", "UNKNOWN_TYPE"),
        ("unknown-version", "UNKNOWN_VERSION"),
        ("retired-version", "VERSION_RETIRED"),
        ("schema-violation", "SCHEMA_VIOLATION"),
        ("oversize", "PAYLOAD_TOO_LARGE"),
        ("wrong-source", "ENVELOPE_INVALID"),
    ],
)
def test_producer_reaches_quarantine(v, monkeypatch, scenario, code):

    monkeypatch.setenv("INGRESS_BUS_NAME", "ingress")
    with patch("services.producer.__main__.aws_clients.client") as client:
        put = client.return_value.put_events
        put.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "bridge"}]}
        result = CliRunner().invoke(cli, ["bad", "--scenario", scenario])
        assert result.exit_code == 0, result.output
        (entry,) = put.call_args.kwargs["Entries"]
    assert entry["EventBusName"] == "ingress"
    body = event_json(
        {
            "version": "0",
            "id": "bridge",
            "account": "123456789012",
            "time": "2026-12-21T00:00:00Z",
            "region": "ap-south-1",
            "resources": [],
            "source": entry["Source"],
            "detail-type": entry["DetailType"],
            "detail": json.loads(entry["Detail"]),
        }
    )
    if scenario == "oversize":
        assert 240 * 1024 < eb_client.entry_size(entry) < 256_000
        assert 240 * 1024 < len(body.encode("utf-8")) < 256_000
    v.process(message(body))
    assert quarantine(v)["errorCode"] == code
    assert "REJECTED#orig" in rows(v)
    v.events.put_events.assert_not_called()


def test_quarantine_cli_leaves_rejection_until_publication(
    v, raw, monkeypatch, tmp_path
):
    from shared import aws_clients
    from tools.resubmit_quarantine import cli as resubmit
    from tools.trace_cli import cli as trace

    raw["detail"]["data"]["amount"] = -1
    raw["detail"]["meta"]["resubmitId"] = "prior"
    v.process(message(raw, ORIGIN))
    rejected = rows(v)["REJECTED#prior"]
    sqs = Mock()
    sqs.receive_message.side_effect = [{"Messages": [message(quarantine(v))]}, {}]
    monkeypatch.setattr(aws_clients, "client", lambda service: sqs)
    monkeypatch.setenv("AWS_REGION", v.cfg.region)
    monkeypatch.setenv("EVENT_LEDGER_TABLE", "ledger")
    monkeypatch.setenv("QUARANTINE_QUEUE_URL", "bad")
    monkeypatch.setenv("INTAKE_QUEUE_URL", "in")
    patch_file = tmp_path / "patch.json"
    patch_file.write_text('{"amount":10}')
    result = CliRunner().invoke(resubmit, ["--patch", str(patch_file), "--execute"])
    assert result.exit_code == 0, (result.output, result.exception)
    sent = sqs.send_message.call_args.kwargs
    assert sent["QueueUrl"] == "in"
    assert sent["MessageAttributes"] == {
        "recoveryOrigin": {"DataType": "String", "StringValue": "resubmit_quarantine"}
    }
    sqs.delete_message.assert_called_once_with(QueueUrl="bad", ReceiptHandle="handle")
    run = json.loads(sent["MessageBody"])["detail"]["meta"]["resubmitId"]
    assert run.startswith("rsb-") and len(run.split("-")[-1]) == 6
    raw["detail"]["meta"]["resubmitId"] = run
    raw["detail"]["data"]["amount"] = 10
    assert sent["MessageBody"] == event_json(raw)
    assert rows(v)["REJECTED#prior"] == rejected
    entry = rows(v)["RESUBMIT#" + run]
    assert entry["patchApplied"] and entry["requestedBy"]
    assert entry["originalErrorCode"] == rejected["errorCode"]
    assert entry["status"] == "RESUBMITTED"
    v.process(message(raw, sent["MessageAttributes"]))
    assert "PUBLISHED#" + run in rows(v)
    assert rows(v)["REJECTED#prior"]["resolvedByRun"] == run
    assert "failureStatus" not in rows(v)["REJECTED#prior"]

    history = CliRunner().invoke(trace, ["--event-id", ID, "--json"])
    assert history.exit_code == 0, history.exception
    assert "private" not in history.output and "rawPayload" not in history.output
    groups = {group["runId"]: group for group in json.loads(history.output)}
    assert groups["prior"]["stages"][-1]["resolvedByRun"] == run
    assert "latencyMs" in groups[run]


@pytest.mark.parametrize("field", ["data", "detail-type", "source"])
def test_unpaired_surrogate_is_quarantined(v, raw, field):
    if field == "data":
        raw["detail"]["data"]["orderId"] = "SURROGATE"
    else:
        raw[field] = "SURROGATE"
    msg = message(raw)
    msg["Body"] = msg["Body"].replace("SURROGATE", "\\ud800")
    v.process(msg)
    assert quarantine(v)["errorCode"] == "ENVELOPE_INVALID"
