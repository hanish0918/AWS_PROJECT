import json
from unittest.mock import Mock, call

import pytest
from click.testing import CliRunner

from shared import aws_clients
from tools import redrive_dlq, resubmit_quarantine, trace_cli


@pytest.fixture
def clients(monkeypatch):
    for name in (
        "AWS_REGION",
        "EVENT_LEDGER_TABLE",
        "QUARANTINE_QUEUE_URL",
        "INTAKE_QUEUE_URL",
        "INTAKE_DLQ_URL",
    ):
        monkeypatch.setenv(name, name)
    sqs = Mock()
    session = Mock()
    monkeypatch.setattr(aws_clients, "client", lambda service: sqs)
    monkeypatch.setattr(aws_clients, "session", lambda: session)
    return sqs, session.resource.return_value.Table.return_value


def invoke(command, args):
    result = CliRunner().invoke(command, args)
    assert result.exit_code == 0, (result.output, result.exception)
    return result.output


def test_trace_correlation(clients):
    _, table = clients
    key = {"eventId": "e", "runId": "orig"}
    table.query.side_effect = [
        {"Items": [key, key], "LastEvaluatedKey": key},
        {"Items": [{"eventId": "other"}]},
        {
            "Items": [
                dict(
                    key,
                    stage="REJECTED#orig",
                    status="REJECTED",
                    ts="2026-01-01T00:00:01.010Z",
                    errorCode="BAD",
                    resolvedByRun="fixed",
                ),
                dict(
                    key,
                    stage="INGESTED#orig",
                    status="INGESTED",
                    ts="2026-01-01T00:00:01.001Z",
                    producedAt="2026-01-01T00:00:00Z",
                ),
                dict(
                    key,
                    stage="RESUBMIT#fixed",
                    status="RESUBMITTED",
                    ts="2026-01-01T00:00:02Z",
                    runId="fixed",
                ),
            ]
        },
        {
            "Items": [
                dict(
                    key,
                    eventId="other",
                    stage="INGESTED#orig",
                    status="INGESTED",
                    ts="2026-01-01T00:00:00Z",
                    producedAt="unknown",
                )
            ]
        },
    ]
    output = invoke(trace_cli.cli, ["--correlation-id", "trace"])
    assert "runId=fixed" in output and "eventId=other" in output
    assert "REJECTED#orig REJECTED +9ms errorCode=BAD resolvedByRun=fixed" in output
    assert output.count("latencyMs=") == 1 and "latencyMs=1010" in output
    first, second, *events = table.query.call_args_list
    assert first.kwargs["IndexName"] == "correlation-index"
    assert second.kwargs["ExclusiveStartKey"] == key
    assert len(events) == 2
    for request in events:
        assert "ProjectionExpression" in request.kwargs
        assert "rawPayload" not in request.kwargs["ExpressionAttributeNames"].values()


def test_trace_by_id_and_failures(clients):
    _, table = clients
    table.query.return_value = {"Items": []}
    assert json.loads(invoke(trace_cli.cli, ["--event-id", "e", "--json"])) == []
    assert table.query.call_args.kwargs["ExpressionAttributeValues"] == {":id": "e"}
    table.query.reset_mock()
    table.query.side_effect = [
        {
            "Items": [
                {
                    "eventId": "e",
                    "stage": status + "#orig",
                    "runId": "orig",
                    "failureTimestamp": "2026-01-01T00:00:00Z",
                }
            ]
        }
        for status in ("REJECTED", "FAILED")
    ]
    result = json.loads(
        invoke(
            trace_cli.cli,
            ["--failures", "--since", "2026-01-01T05:30:00+05:30", "--json"],
        )
    )
    assert {row["status"] for row in result[0]["stages"]} == {"REJECTED", "FAILED"}
    for request, status in zip(
        table.query.call_args_list, ("REJECTED", "FAILED"), strict=True
    ):
        assert request.kwargs["IndexName"] == "failure-index"
        assert request.kwargs["ExpressionAttributeValues"] == {
            ":s": status,
            ":t": "2026-01-01T00:00:00.000Z",
        }
        assert ">=" in request.kwargs["KeyConditionExpression"]


@pytest.mark.parametrize(
    "args",
    [
        "",
        "--event-id e --failures",
        "--event-id e --since today",
        "--failures --since invalid",
    ],
)
def test_bad_trace_options(args):
    assert CliRunner().invoke(trace_cli.cli, args).exit_code == 2


@pytest.mark.parametrize("queue", ["fraud", "billing", "audit", "analytics", "intake"])
def test_redrive(clients, monkeypatch, queue):
    sqs, _ = clients
    monkeypatch.setenv(queue.upper() + "_DLQ_URL", "dead")
    monkeypatch.setenv(queue.upper() + "_QUEUE_URL", "work")
    sqs.get_queue_attributes.side_effect = [
        {"Attributes": {"QueueArn": arn}} for arn in ("src", "dst")
    ]
    sqs.start_message_move_task.return_value = {"TaskHandle": "task"}
    assert "task" in invoke(redrive_dlq.cli, ["--queue", queue])
    assert sqs.get_queue_attributes.call_args_list == [
        call(QueueUrl=url, AttributeNames=["QueueArn"]) for url in ("dead", "work")
    ]
    sqs.start_message_move_task.assert_called_once_with(
        SourceArn="src", DestinationArn="dst"
    )


def test_status_cancel(clients):
    sqs, _ = clients
    sqs.get_queue_attributes.return_value = {"Attributes": {"QueueArn": "src"}}
    tasks = [{"Status": "COMPLETED"}, {"Status": "RUNNING", "TaskHandle": "task"}]
    sqs.list_message_move_tasks.return_value = {"Results": tasks}
    args = ["--queue", "intake"]
    assert json.loads(invoke(redrive_dlq.cli, args + ["--status"])) == tasks
    invoke(redrive_dlq.cli, args + ["--cancel"])
    sqs.list_message_move_tasks.assert_called_with(SourceArn="src")
    tasks.pop()
    assert CliRunner().invoke(redrive_dlq.cli, args + ["--cancel"]).exit_code == 1
    sqs.cancel_message_move_task.assert_called_once_with(TaskHandle="task")
    assert (
        CliRunner().invoke(redrive_dlq.cli, args + ["--cancel", "--status"]).exit_code
        == 2
    )
    assert CliRunner().invoke(redrive_dlq.cli, ["--queue", "quarantine"]).exit_code == 2
    sqs.start_message_move_task.assert_not_called()


def quarantined(key="e", code="BAD", truncated=False):
    raw = {
        "source": "acme.orders",
        "detail-type": "order.created",
        "detail": {
            "meta": {"eventId": key, "correlationId": "c"},
            "data": {"private": "hidden"},
        },
    }
    record = {
        "ledgerEventId": key,
        "errorCode": code,
        "originalBody": json.dumps(raw),
        "originalBodyTruncated": truncated,
    }
    return {
        "Body": json.dumps(record),
        "ReceiptHandle": key + code,
        "MessageId": key + code,
    }


def test_preview_and_filters(clients):
    sqs, table = clients
    sqs.receive_message.side_effect = [
        {"Messages": [msg]}
        for msg in (quarantined("x"), quarantined(code="OTHER"), quarantined())
    ]
    output = invoke(resubmit_quarantine.cli, "--event-id e --error-code BAD --max 1")
    assert "Dry run e BAD rsb-" in output and "hidden" not in output
    assert sqs.change_message_visibility.call_count == 3
    sqs.send_message.assert_not_called()
    sqs.delete_message.assert_not_called()
    table.put_item.assert_not_called()


def test_truncated(clients):
    sqs, table = clients
    sqs.receive_message.side_effect = [{"Messages": [quarantined(truncated=True)]}, {}]
    result = CliRunner().invoke(resubmit_quarantine.cli, "--execute")
    assert result.exit_code == 1 and "Truncated" in result.output
    sqs.send_message.assert_not_called()
    sqs.delete_message.assert_not_called()
    table.put_item.assert_not_called()


@pytest.mark.parametrize("failure", ["send", "ledger"])
def test_preserve_on_failure(clients, failure):
    sqs, table = clients
    sqs.receive_message.return_value = {"Messages": [quarantined()]}
    operation = sqs.send_message if failure == "send" else table.put_item
    operation.side_effect = RuntimeError("offline")
    result = CliRunner().invoke(resubmit_quarantine.cli, "--execute --max 1")
    assert isinstance(result.exception, RuntimeError)
    sqs.delete_message.assert_not_called()
    table.update_item.assert_not_called()
    sqs.change_message_visibility.assert_called_once_with(
        QueueUrl="QUARANTINE_QUEUE_URL", ReceiptHandle="eBAD", VisibilityTimeout=0
    )


def test_merge_patch():
    assert resubmit_quarantine.merge_patch(
        {"nested": {"x": 1, "y": 2}, "list": [1]},
        {"nested": {"x": None, "z": 3}, "list": [2], "new": {"x": 1}},
    ) == {"nested": {"y": 2, "z": 3}, "list": [2], "new": {"x": 1}}


@pytest.mark.parametrize("patch", ["null", "[]", "{", '{"amount":1e-999}'])
def test_invalid_patch_before_receive(clients, tmp_path, patch):
    sqs, _ = clients
    path = tmp_path / "patch.json"
    path.write_text(patch)
    assert (
        CliRunner().invoke(resubmit_quarantine.cli, ["--patch", str(path)]).exit_code
        == 2
    )
    sqs.receive_message.assert_not_called()


def test_unmatched_redelivery_stops_polling(clients):
    sqs, _ = clients
    msg = quarantined()
    sqs.receive_message.side_effect = [
        {"Messages": [msg]},
        {"Messages": [dict(msg, ReceiptHandle="latest")]},
    ]
    invoke(resubmit_quarantine.cli, "--event-id missing")
    sqs.change_message_visibility.assert_called_once_with(
        QueueUrl="QUARANTINE_QUEUE_URL", ReceiptHandle="latest", VisibilityTimeout=0
    )


def test_unsafe_body_is_not_silently_rounded(clients):
    sqs, _ = clients
    msg = quarantined()
    msg["Body"] = msg["Body"].replace('\\"hidden\\"', "1e-999")
    sqs.receive_message.return_value = {"Messages": [msg]}
    result = CliRunner().invoke(resubmit_quarantine.cli, "--execute --max 1")
    assert result.exit_code == 1 and "rounded to zero" in result.output
    sqs.send_message.assert_not_called()
