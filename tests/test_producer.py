import json
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest
from click.testing import CliRunner

from services.producer.__main__ import cli
from shared.constants import SOURCES


@pytest.fixture
def ingress(monkeypatch):
    monkeypatch.setenv("INGRESS_BUS_NAME", "ingress")
    with patch("services.producer.__main__.aws_clients.client") as client:

        def accept(*, Entries):
            return {
                "FailedEntryCount": 0,
                "Entries": [{"EventId": "ok"} for _ in Entries],
            }

        client.return_value.put_events.side_effect = accept
        yield client


def sent(ingress, args):
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    ingress.assert_called_once_with("events")
    entries = [
        e
        for call in ingress.return_value.put_events.call_args_list
        for e in call.kwargs["Entries"]
    ]
    assert all(e["EventBusName"] == "ingress" for e in entries)
    metas = [json.loads(e["Detail"])["meta"] for e in entries]
    assert result.output.splitlines() == [
        f"eventId={m['eventId']} correlationId={m['correlationId']}" for m in metas
    ]
    assert len({m["eventId"] for m in metas}) == len(entries)
    return entries


@pytest.mark.parametrize(
    "kind,event_type,version",
    [
        ("order", "order.created", "1.0"),
        ("order", "order.created", "1.1"),
        ("order", "order.created", "2.0"),
        ("payment", "payment.captured", "1.0"),
        ("inventory", "inventory.reserved", "1.0"),
    ],
)
def test_send(ingress, kind, event_type, version):
    args = ["send", "--type", kind, "--version", version]
    if kind != "inventory":
        args.extend(["--amount", "2345.5"])
    (entry,) = sent(ingress, args)
    assert entry["DetailType"] == event_type
    assert entry["Source"] == SOURCES[event_type]
    detail = json.loads(entry["Detail"])
    assert detail["meta"]["schemaVersion"] == version
    jsonschema.validate(
        detail["meta"], json.loads(Path("schemas/_envelope/meta.1.0.json").read_text())
    )
    data = detail["data"]
    jsonschema.validate(
        data, json.loads(Path(f"schemas/{event_type}/{version}.json").read_text())
    )
    assert "simulateFailConsumer" not in data
    assert ("couponCode" in data) == (version == "1.1")
    if version == "2.0":
        assert "amount" not in data and "currency" not in data
        assert data["money"] == {"amount": 2345.5, "currency": "INR"}
    elif kind != "inventory":
        assert data["amount"] == 2345.5


def test_count_and_fault(ingress):
    entries = sent(
        ingress,
        ["send", "--type", "order", "--count", "11", "--fail-consumer", "fraud"],
    )
    assert len(entries) == 11
    for entry in entries:
        detail = json.loads(entry["Detail"])
        assert detail["meta"]["schemaVersion"] == "1.0"
        assert detail["data"]["simulateFailConsumer"] == "fraud"


def test_all(ingress):
    entries = sent(ingress, ["bad", "--scenario", "all"])
    assert len(entries) == 7
    assert entries[-1]["Source"] == "acme.payments"


@pytest.mark.parametrize(
    "args",
    ["--count 0", "--version 2.0", "--amount -1", "--amount nan", "--amount inf"],
)
def test_invalid_input(ingress, args):
    result = CliRunner().invoke(cli, f"send --type payment {args}".split())
    assert result.exit_code == 2
    ingress.assert_not_called()


def test_failed_publication(ingress, monkeypatch):
    monkeypatch.setattr("shared.eb_client.MAX_ATTEMPTS", 1)
    put = ingress.return_value.put_events
    put.side_effect = None
    put.return_value = {
        "FailedEntryCount": 1,
        "Entries": [{"ErrorCode": "InternalFailure"}],
    }
    result = CliRunner().invoke(cli, ["send", "--type", "order"])
    assert result.exit_code == 1
    assert "failed to publish" in result.output
