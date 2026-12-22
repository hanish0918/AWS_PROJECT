import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from shared import aws_clients
from tools.replay_cli import cli

B = "b --consumer fraud --event-id e --yes"
A = "a --consumer fraud --from 2026-01-01 --to 2026-01-02 --name "
TS = "2026-01-01T12:00:00.000Z"


@pytest.fixture
def clients(monkeypatch):
    for name in (
        "AWS_REGION",
        "DOMAIN_BUS_NAME",
        "DOMAIN_BUS_ARN",
        "DOMAIN_ARCHIVE_ARN",
        "EVENT_LEDGER_TABLE",
        "FRAUD_RULE_ARN",
    ):
        monkeypatch.setenv(name, name)
    session, events = Mock(), Mock()
    monkeypatch.setattr(aws_clients, "session", lambda: session)
    monkeypatch.setattr(aws_clients, "client", lambda service: events)
    events.put_events.return_value = {
        "FailedEntryCount": 0,
        "Entries": [{"EventId": "eb"}],
    }
    table = session.resource.return_value.Table.return_value
    body = json.dumps(
        {
            "source": "acme.orders",
            "detail-type": "order.created",
            "detail": {
                "meta": {
                    "eventId": "e",
                    "correlationId": "c",
                    "resubmitId": "rsb-good",
                    "schemaVersion": "1.0",
                },
                "data": {"amount": 1200, "note": "é"},
            },
        },
        ensure_ascii=False,
    )
    pub = {
        "runId": "rsb-good",
        "ts": TS,
        "payloadSha256": hashlib.sha256(body.encode()).hexdigest(),
    }
    table.query.return_value = {"Items": [pub]}
    table.get_item.return_value = {"Item": {"rawPayload": body, "ts": TS}}
    return table, events


def run(args, code=0, answer=None):
    result = CliRunner().invoke(cli, args.split(), input=answer)
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def test_targeted(clients):
    table, events = clients
    table.query.return_value["Items"].append({"runId": "orig", "ts": "2025"})
    out = run(B)
    assert (
        table.query.call_args.kwargs["ExpressionAttributeValues"][":prefix"]
        == "PUBLISHED#"
    )
    assert table.get_item.call_args.kwargs["Key"]["stage"] == "INGESTED#rsb-good"
    (entry,) = events.put_events.call_args.kwargs["Entries"]
    meta = json.loads(entry["Detail"])["meta"]
    assert meta["replayTarget"] == "fraud" and meta["replaySourceRun"] == "rsb-good"
    assert "resubmitId" not in meta and meta["eventId"] == "e"
    assert entry["EventBusName"] == "DOMAIN_BUS_NAME" and "é" in entry["Detail"]
    for name in ("billing", "audit", "fraud"):
        for suffix in ("", "_replay"):
            pattern = json.loads(
                Path(f"infra/patterns/{name}{suffix}.json").read_text()
            )
            for branch in (
                pattern.get("$or") or pattern.get("detail", {}).get("$or") or [pattern]
            ):
                targets = branch.get("detail", branch)["meta"]["replayTarget"]
                assert (meta["replayTarget"] in targets) == (
                    name == "fraud" and bool(suffix)
                )
                assert targets == ([name] if suffix else [{"exists": False}])
    row = table.put_item.call_args.kwargs["Item"]
    assert row["stage"] == "REPLAY#" + meta["replayId"] and row["status"] == "REQUESTED"
    assert out.index("Plan") < out.index(meta["replayId"])
    table.update_item.assert_not_called()


@pytest.mark.parametrize("source", ["", " --source-run rsb-good"])
@pytest.mark.parametrize(
    "bad", ["rejected", "missing", "changed", "omitted", "expired", "no-body"]
)
def test_unsafe(clients, bad, source):
    table, events = clients
    pub = table.query.return_value["Items"][0]
    item = table.get_item.return_value["Item"]
    if bad == "rejected":
        table.query.return_value["Items"] = []
    elif bad == "missing":
        del pub["payloadSha256"]
    elif bad == "changed":
        item["rawPayload"] += " "
    elif bad == "omitted":
        item["rawPayloadOmitted"] = True
    elif bad == "expired":
        item["expiresAt"] = 1
    else:
        del item["rawPayload"]
    assert "Warning" in run(B + source)
    events.put_events.assert_not_called()
    table.put_item.assert_not_called()


def test_filters(clients):
    table, events = clients
    assert "Warning" in run(B + " --source-run orig")
    assert "Plan: 0" in run(B + " --only-failed")
    table.get_item.side_effect = [
        {"Item": {"failureStatus": "FAILED"}},
        table.get_item.return_value,
    ]
    assert "Plan: 1" in run(B + " --only-failed --dry-run")
    assert (
        table.get_item.call_args_list[-2].kwargs["Key"]["stage"]
        == "CONSUMED#fraud#rsb-good"
    )
    table.get_item.side_effect = None
    run(B.removesuffix(" --yes"), answer="n\n")
    events.put_events.assert_not_called()
    table.put_item.assert_not_called()


@pytest.mark.parametrize(
    "selector,index",
    [
        ("--correlation-id c", "correlation-index"),
        (
            "--event-type order.created --from 2026-01-01 --to 2026-01-02",
            "eventtype-index",
        ),
    ],
)
def test_index(clients, selector, index):
    table, events = clients
    key = {"eventId": "e"}
    table.query.side_effect = [
        {"Items": [key], "LastEvaluatedKey": key},
        {"Items": [key]},
        table.query.return_value,
    ]
    run("b --consumer fraud --yes " + selector)
    assert table.query.call_args_list[0].kwargs["IndexName"] == index
    events.put_events.assert_called_once()


def test_limit(clients):
    table, events = clients
    page = {"Items": [{"eventId": str(i)} for i in range(101)]}
    table.query.return_value = page
    cmd = "b --consumer fraud --correlation-id c --yes"
    assert "--max-events" in run(cmd, 2)
    table.query.side_effect = [page] + [{"Items": []}] * 101
    assert "Plan: 0" in run(cmd + " --max-events 101")
    events.put_events.assert_not_called()


@pytest.mark.parametrize("name", ["oRiG", "RpL-test", "RSB-name", "a" * 65, "bad#name"])
def test_reserved(clients, name):
    run(A + name, 2)
    clients[1].start_replay.assert_not_called()


def test_archive(clients):
    events = clients[1]
    events.start_replay.return_value = {"State": "STARTING"}
    assert "demo STARTING" in run(A + "demo")
    assert events.start_replay.call_args.kwargs["Destination"] == {
        "Arn": "DOMAIN_BUS_ARN",
        "FilterArns": ["FRAUD_RULE_ARN"],
    }
    events.describe_replay.return_value = {"State": "COMPLETED"}
    assert "demo COMPLETED" in run("a-status demo")
    policy = (
        Path("infra/iam.tf")
        .read_text()
        .split('data "aws_iam_policy_document" "replay" {')[1]
    )
    assert (
        "aws_cloudwatch_event_bus.domain.arn"
        in policy.split('"events:StartReplay"')[1].split("}")[0]
    )
