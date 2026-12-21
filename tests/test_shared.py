import json
import signal
from unittest.mock import Mock

import pytest

from shared import aws_clients, config, constants, shutdown
from shared.logging_utils import log


def test_config(monkeypatch):
    for name in (
        "AWS_REGION",
        "CONSUMER_NAME",
        "LEDGER_TTL_DAYS",
        "LOG_LEVEL",
        "ALLOW_FAULT_INJECTION",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="AWS_REGION, CONSUMER_NAME"):
        config.load_config("CONSUMER_NAME")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("CONSUMER_NAME", "audit")
    assert config.load_config("CONSUMER_NAME") == config.Config(
        "ap-south-1", {"CONSUMER_NAME": "audit"}, 90, "INFO", False
    )
    for name, good in (
        ("LEDGER_TTL_DAYS", "0"),
        ("ALLOW_FAULT_INJECTION", "true"),
        ("LOG_LEVEL", "debug"),
    ):
        monkeypatch.setenv(name, "invalid")
        with pytest.raises(ValueError, match=name):
            config.load_config()
        monkeypatch.setenv(name, good)
    assert config.load_config() == config.Config("ap-south-1", {}, 0, "DEBUG", True)


def test_factory(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(aws_clients.boto3, "Session", factory)
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    assert aws_clients.client("events") is factory.return_value.client.return_value
    factory.assert_called_once_with(region_name="ap-south-1")
    cfg = factory.return_value.client.call_args.kwargs["config"]
    assert cfg.retries is not aws_clients.client_config().retries
    factory.return_value.client.assert_called_once_with("events", config=cfg)
    assert cfg.retries == {"mode": "adaptive", "max_attempts": 5}
    assert (cfg.connect_timeout, cfg.read_timeout) == (5, 25)


def test_constants():
    assert constants.IDEMPOTENCY_TTL_DAYS == 15
    assert constants.SOURCES == {
        "order.created": "acme.orders",
        "payment.captured": "acme.payments",
        "inventory.reserved": "acme.inventory",
    }


def test_log(capsys):
    log(
        "audit",
        "ERROR",
        "first\nsecond",
        event_id="e",
        correlation_id="c",
        run_id="orig",
        stage="CONSUMED",
        latency_ms=5,
        error_code="failed",
    )
    for kwargs in (
        {"rawPayload": "secret"},
        {"detail": {"data": "secret"}},
        {"event_id": {"data": "secret"}},
    ):
        with pytest.raises(TypeError):
            log("audit", "ERROR", "bad", **kwargs)
    (line,) = capsys.readouterr().out.splitlines()
    record = json.loads(line)
    assert record.pop("ts").endswith("Z")
    assert record == {
        "level": "ERROR",
        "service": "audit",
        "msg": "first\nsecond",
        "eventId": "e",
        "correlationId": "c",
        "runId": "orig",
        "stage": "CONSUMED",
        "latencyMs": 5,
        "errorCode": "failed",
    }


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_shutdown(monkeypatch, sig):
    handlers = {}
    monkeypatch.setattr(signal, "signal", handlers.__setitem__)
    controller = shutdown.ShutdownController()
    assert not controller.requested
    handlers[sig](sig, None)
    assert controller.requested


def test_heartbeat(monkeypatch):
    path = Mock()
    monkeypatch.setattr(shutdown, "Path", path)
    shutdown.heartbeat()
    path.assert_called_once_with("/tmp/healthy")
    path.return_value.touch.assert_called_once_with()
