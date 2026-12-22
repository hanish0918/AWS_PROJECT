from datetime import datetime
from unittest.mock import Mock, patch

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from moto import mock_aws

from services.consumers import (
    analytics_worker,
    audit_worker,
    base_worker,
    billing_worker,
    fraud_worker,
)
from shared.unwrap_event import event_json, unwrap_event


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("EVENT_LEDGER_TABLE", "ledger")
    monkeypatch.setenv("IDEMPOTENCY_TABLE", "keys")
    monkeypatch.delenv("ALLOW_FAULT_INJECTION", raising=False)
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="ap-south-1")
        for table, names in [("ledger", ["eventId", "stage"]), ("keys", ["key"])]:
            db.create_table(
                TableName=table,
                BillingMode="PAY_PER_REQUEST",
                KeySchema=[
                    {"AttributeName": k, "KeyType": t}
                    for k, t in zip(names, ["HASH", "RANGE"])
                ],
                AttributeDefinitions=[
                    {"AttributeName": k, "AttributeType": "S"} for k in names
                ],
            )
        w = base_worker.BaseConsumer("fraud", "queue", Mock(wraps=fraud_worker.handle))
        w.sqs = Mock()
        yield w


def message(count=1, *, data=None, kind="order.created", archive=None, **meta):
    raw = {
        "id": "bridge",
        "source": "acme.orders",
        "detail-type": kind,
        "detail": {
            "meta": {
                "eventId": "e",
                "correlationId": "c",
                "schemaVersion": "1.0",
                **meta,
            },
            "data": data if data is not None else {"amount": 1000},
        },
    }
    if archive:
        raw["replay-name"] = archive
    return {
        "Body": event_json(raw),
        "MessageId": "m",
        "ReceiptHandle": "h",
        "Attributes": {"ApproximateReceiveCount": str(count)},
    }


def row(w, run="orig", event="e"):
    return w.history.get_item(Key={"eventId": event, "stage": f"CONSUMED#fraud#{run}"})[
        "Item"
    ]


def test_duplicate_and_expiration(worker, capsys):
    w = worker
    msg = message(
        data={"simulateFailConsumer": "fraud", "amount": 1000, "orderId": "private"}
    )
    with patch.object(w.keys, "get_item", wraps=w.keys.get_item) as read:
        w.process(msg)
        w.process(msg)
        assert read.call_args.kwargs == {
            "Key": {"key": "fraud#e#orig"},
            "ConsistentRead": True,
        }
    w.handler.assert_called_once()
    assert w.sqs.delete_message.call_count == 2
    output = capsys.readouterr().out
    assert "duplicate skip" in output and "private" not in output
    done = row(w)
    assert done["result"] == "REVIEW" and done["status"] == "PROCESSED"
    item = w.keys.scan()["Items"][0]
    assert (
        item["expiresAt"]
        == int(datetime.fromisoformat(done["processedAt"]).timestamp()) + 15 * 86400
    )


def test_retry_preserves_history_without_ledger_reads(worker):
    w = worker
    w.handler.side_effect = [ValueError()] + [RuntimeError()] * 5 + ["CLEAR"]
    with patch.object(w.history, "get_item", side_effect=AssertionError) as read:
        for n in range(1, 7):
            w.process(message(n))
            w.sqs.change_message_visibility.assert_called_with(
                QueueUrl="queue", ReceiptHandle="h", VisibilityTimeout=n * 10
            )
        w.sqs.delete_message.assert_not_called()
        assert not w.keys.scan()["Items"]
        w.process(message(7))
        read.assert_not_called()
    done = row(w)
    assert done["attempts"] == 6 and done["receiveCount"] == 7
    assert done["lastError"] == "RuntimeError"
    assert [a["error"] for a in done["attemptLog"]] == ["RuntimeError"] * 5
    assert done["status"] == "PROCESSED"
    assert "failureStatus" not in done and "failureTimestamp" not in done
    w.sqs.delete_message.assert_called_once()


def test_late_failure_and_duplicate_race(worker):
    w = worker
    w.process(message())
    before = row(w)
    with patch.object(w.keys, "get_item", return_value={}):
        w.process(message(2, data={"amount": 1}))
        assert w.sqs.delete_message.call_count == 2
        w.handler.side_effect = ValueError
        w.process(message(3))
    assert row(w) == before
    assert w.sqs.delete_message.call_count == 2


def test_transaction_rolls_back_if_ledger_condition_fails(worker):
    w = worker
    client = w.keys.meta.client
    original = client.transact_write_items

    def cancel(TransactItems):
        TransactItems[1]["Update"]["ConditionExpression"] = "attribute_exists(#status)"
        return original(TransactItems=TransactItems)

    with patch.object(client, "transact_write_items", side_effect=cancel):
        w.process(message())
    assert not w.keys.scan()["Items"]
    assert row(w)["failureStatus"] == "FAILED"
    w.sqs.delete_message.assert_not_called()


def test_replay_resolves_only_its_published_source(worker):
    w = worker
    w.handler.side_effect = [ValueError(), ValueError(), "CLEAR", "REVIEW"]
    w.process(message())
    w.process(message(resubmitId="fixed"))
    w.process(message(replayId="retry", replaySourceRun="fixed"))
    assert row(w, "fixed")["resolvedByRun"] == "retry"
    assert row(w, "fixed")["status"] == "FAILED"
    assert "failureStatus" not in row(w, "fixed")
    assert row(w)["failureStatus"] == "FAILED"
    w.process(message(archive="archive"))
    assert row(w)["resolvedByRun"] == "archive"
    assert "failureTimestamp" not in row(w)
    assert row(w, "retry")["result"] == "CLEAR"
    assert row(w, "archive")["result"] == "REVIEW"
    assert w.keys.scan()["Count"] == 2


def test_consumer_leaves_validator_records_untouched(worker):
    w = worker
    records = [
        {"eventId": "e", "stage": "REJECTED#orig", "failureStatus": "REJECTED"},
        {"eventId": "e", "stage": "INGESTED#fixed", "rawPayload": "latest"},
        {"eventId": "e", "stage": "PUBLISHED#fixed", "payloadSha256": "digest"},
    ]
    for record in records:
        w.history.put_item(Item=record)
    w.process(message(resubmitId="fixed"))
    assert row(w, "fixed")["status"] == "PROCESSED"
    assert all(record in w.history.scan()["Items"] for record in records)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999", "1e-999"])
def test_invalid_numbers_never_reach_handler(worker, token):
    msg = message()
    msg["Body"] = msg["Body"].replace("1000", token)
    worker.process(msg)
    assert row(worker)["lastError"] == "ENVELOPE_INVALID"
    worker.handler.assert_not_called()
    worker.sqs.delete_message.assert_not_called()


@pytest.mark.parametrize(
    "body,key", [("bad", "sqs-m"), ('{"id":"bridge"}', "eb-bridge")]
)
def test_fallback_and_backoff_cap(worker, body, key):
    worker.process(dict(message(9), Body=body))
    assert row(worker, event=key)["status"] == "FAILED"
    worker.sqs.change_message_visibility.assert_called_once_with(
        QueueUrl="queue", ReceiptHandle="h", VisibilityTimeout=60
    )
    worker.sqs.delete_message.assert_not_called()


def test_fault_injection_and_dead_letter(worker, monkeypatch):
    monkeypatch.setenv("ALLOW_FAULT_INJECTION", "true")
    w = base_worker.BaseConsumer("fraud", "queue", fraud_worker.handle)
    sqs = w.sqs
    dlq = sqs.create_queue(QueueName="dead")["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]
    url = sqs.create_queue(
        QueueName="fraud",
        Attributes={
            "RedrivePolicy": event_json(
                {"deadLetterTargetArn": arn, "maxReceiveCount": 3}
            )
        },
    )["QueueUrl"]
    w.queue_url = url
    body = message(data={"amount": 1000, "simulateFailConsumer": "fraud"})["Body"]
    sqs.send_message(QueueUrl=url, MessageBody=body)
    for n in range(1, 4):
        msg = sqs.receive_message(
            QueueUrl=url, AttributeNames=["ApproximateReceiveCount"]
        )["Messages"][0]
        w.process(msg)
        assert row(w)["attempts"] == n
        assert row(w)["lastError"] == "SimulatedFailure"
        sqs.change_message_visibility(
            QueueUrl=url, ReceiptHandle=msg["ReceiptHandle"], VisibilityTimeout=0
        )
    assert not sqs.receive_message(QueueUrl=url).get("Messages")
    assert sqs.receive_message(QueueUrl=dlq)["Messages"][0]["Body"] == body
    assert not w.keys.scan()["Items"]


def test_handlers():
    event = unwrap_event(
        message(
            schemaVersion="1.1",
            data={"amount": 999, "couponCode": "new", "orderId": "abc"},
        )
    )
    assert billing_worker.handle(event) == "INVOICE:abc"
    assert fraud_worker.handle(event) == "CLEAR"
    payment = unwrap_event(
        message(kind="payment.captured", data={"orderId": "pay", "paymentId": "p"})
    )
    assert billing_worker.handle(payment) == "INVOICE:pay"
    assert audit_worker.handle(payment) == "AUDITED"
    assert analytics_worker.handle(payment) == "COUNTED"
    v2 = unwrap_event(message(schemaVersion="2.0", data={"money": {"amount": 1000}}))
    assert fraud_worker.handle(v2) == "REVIEW"


def test_delete_error_redelivers_as_duplicate(worker):
    worker.sqs.delete_message.side_effect = [
        EndpointConnectionError(endpoint_url="offline"),
        None,
    ]
    worker.process(message())
    worker.process(message(2))
    assert worker.sqs.delete_message.call_count == 2
    worker.handler.assert_called_once()
    assert row(worker)["status"] == "PROCESSED"


def test_best_effort_resolution(worker):
    worker.history.update_item = Mock(
        side_effect=EndpointConnectionError(endpoint_url="offline")
    )
    worker.process(message(replayId="retry"))
    worker.history.update_item.assert_called_once()
    worker.sqs.delete_message.assert_called_once()
    assert row(worker, "retry")["status"] == "PROCESSED"


def test_worker_loop(worker):
    stop = Mock(requested=False)
    worker.sqs.receive_message.side_effect = [
        {},
        EndpointConnectionError(endpoint_url="offline"),
        {"Messages": [message()]},
        {"Messages": [message(2)]},
    ]
    with (
        patch.object(base_worker, "heartbeat") as beat,
        patch.object(base_worker, "sleep"),
    ):
        worker.run(stop, once=True)
        assert beat.call_count == 1
        worker.run(stop, max_messages=2)
        assert beat.call_count == 4
        assert worker.sqs.delete_message.call_count == 2
        stop.requested = True
        worker.run(stop)
        assert beat.call_count == 4


def test_cli(monkeypatch):
    monkeypatch.setenv("CONSUMER_NAME", "audit")
    monkeypatch.setenv("CONSUMER_QUEUE_URL", "queue")
    monkeypatch.setattr("sys.argv", ["audit_worker", "--once", "--max-messages", "3"])
    with (
        patch.object(base_worker, "BaseConsumer") as consumer,
        patch.object(base_worker, "ShutdownController") as stop,
    ):
        base_worker.main(audit_worker.handle)
        consumer.assert_called_once_with("audit", "queue", audit_worker.handle)
        consumer.return_value.run.assert_called_once_with(
            stop.return_value, once=True, max_messages=3
        )


def test_bounded_utf8_result(worker):
    worker.handler = billing_worker.handle
    worker.process(message(data={"orderId": "李" * 500}))
    assert row(worker)["result"] == "INVOICE:" + "李" * 338


def test_idempotency_read_outage_is_retried(worker):
    worker.keys.get_item = Mock(
        side_effect=EndpointConnectionError(endpoint_url="offline")
    )
    worker.process(message())
    worker.handler.assert_not_called()
    worker.sqs.delete_message.assert_not_called()
    assert not worker.history.scan()["Items"]


def test_replay_of_maximum_size_event_is_accepted(worker):
    data = {"amount": 1000, "pad": ""}
    size = len(message(data=data)["Body"].encode())
    data["pad"] = "x" * (240 * 1024 - size)
    msg = message(data=data, replayTarget="fraud", replayId="rpl-1")
    assert len(msg["Body"].encode()) > 240 * 1024
    worker.process(msg)
    assert row(worker, "rpl-1")["status"] == "PROCESSED"


def test_attempt_log_keeps_newest_across_redrive(worker):
    errors = [type(f"E{n}", (Exception,), {}) for n in range(1, 8)]
    worker.handler.side_effect = errors
    for count in (1, 2, 3, 1, 2, 3, 1):
        worker.process(message(count))
    done = row(worker)
    assert [a["error"] for a in done["attemptLog"]] == ["E3", "E4", "E5", "E6", "E7"]
    assert done["attempts"] == 7


def test_duplicate_delivery_still_resolves_source_failure(worker):
    worker.handler.side_effect = [ValueError(), "CLEAR"]
    worker.process(message())
    replay = message(replayTarget="fraud", replayId="rpl-1")
    with patch.object(worker, "resolve"):  # stopped before resolving
        worker.process(replay)
    assert row(worker)["failureStatus"] == "FAILED"
    worker.process(replay)
    assert row(worker)["resolvedByRun"] == "rpl-1"
    assert "failureStatus" not in row(worker)
