import json
from unittest.mock import Mock

import pytest
import verify_loose_coupling as proof
from botocore.exceptions import ClientError


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("EVENT_LEDGER_TABLE", "ledger")
    monkeypatch.setenv("QUARANTINE_QUEUE_URL", "queue")
    monkeypatch.delenv("ANALYTICS_QUEUE_URL", raising=False)
    monkeypatch.setattr(proof, "session", Mock())
    monkeypatch.setattr(proof.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(proof, "command", Mock(return_value=""))
    return proof.Live()


def processed(names, version="1.0"):
    return {
        "PUBLISHED#orig": {"status": "PUBLISHED"},
        "INGESTED#orig": {
            "schemaVersion": version,
            "rawPayload": json.dumps(
                {
                    "detail": {
                        "meta": {"schemaVersion": version},
                        "data": {"couponCode": "x"},
                    }
                }
            ),
        },
        **{f"CONSUMED#{name}#orig": {"status": "PROCESSED"} for name in names},
    }


def test_versions_and_analytics(lab, monkeypatch):
    rows = {
        "one": processed(lab.names),
        "two": processed(lab.names - {"billing"}, "2.0"),
        "new": processed(lab.names, "1.1"),
    }
    lab.rows = rows.__getitem__
    monkeypatch.setattr(
        proof,
        "order",
        lambda version="1.0": {"1.0": "one", "1.1": "new", "2.0": "two"}[version],
    )
    assert "one" in lab.versions()
    assert "new" in lab.additive()
    rows["two"] = processed(lab.names, "2.0")
    with pytest.raises(TimeoutError):
        lab.versions()
    lab.names.add("analytics")
    monkeypatch.setenv("BEFORE_ANALYTICS", "ref")
    rows["one"] = processed(lab.names)
    assert "analytics" in lab.analytics()
    proof.command.return_value = "services changed"
    with pytest.raises(ValueError):
        lab.analytics()


@pytest.mark.parametrize("broken", [True, False])
def test_outage(lab, broken):
    proof.command.side_effect = ["", "", " ".join(f"eventId={i}" for i in range(5)), ""]
    lab.depth = Mock(side_effect=[0] + [0 if broken else 5] * 61)
    lab.rows = Mock(
        side_effect=[processed(lab.names - {"fraud"})] * 5 + [processed(lab.names)] * 10
    )
    if broken:
        with pytest.raises(TimeoutError):
            lab.outage()
    else:
        assert "0 to 5" in lab.outage()
    proof.command.assert_called_with("docker", "compose", "start", "fraud-worker")


@pytest.mark.parametrize("fault", ["none", "message", "consumer", "alert"])
def test_mixed(lab, monkeypatch, fault):
    rows = {}
    messages = []
    for i, (key, code) in enumerate(proof.BAD.items()):
        rows[str(i)] = processed(lab.names - ({"billing"} if i % 2 else set()))
        rows[key] = {
            "REJECTED#orig": {
                "status": "REJECTED",
                "errorCode": code,
                "quarantineMessageId": key,
            }
        }
        messages.append(
            {
                "MessageId": key,
                "ReceiptHandle": key,
                "Body": json.dumps({"errorCode": code, "ledgerEventId": key}),
            }
        )
    if fault == "message":
        messages[1]["Body"] = messages[0]["Body"]
    if fault == "consumer":
        rows["oversize"].update(processed(lab.names))
    lab.rows = rows.__getitem__
    lab.depth = Mock(side_effect=[0, 6, 6])
    lab.sqs.receive_message.return_value = {"Messages": messages}
    monkeypatch.setattr(proof, "order", Mock(side_effect=list("012345")))
    monkeypatch.setattr(proof, "send", lambda *args: [args[-1]])
    monkeypatch.setattr(
        "builtins.input", lambda prompt: "no" if fault == "alert" else "yes"
    )
    if fault == "none":
        assert "six rejections" in lab.mixed()
    else:
        with pytest.raises(ValueError):
            lab.mixed()
    assert lab.sqs.change_message_visibility.call_count == 6


@pytest.mark.parametrize("fault", ["none", "queue", "row"])
def test_replay_isolation(lab, monkeypatch, fault):
    monkeypatch.setattr(proof, "order", lambda: "e")
    before = processed(lab.names)
    after = {
        **before,
        "REPLAY#rpl-1": {},
        "CONSUMED#fraud#rpl-1": {"status": "PROCESSED"},
    }
    if fault == "row":
        after["CONSUMED#audit#rpl-1"] = {}
    lab.rows = Mock(side_effect=[before] * 3 + [after] * 2)
    lab.depth = Mock(side_effect=[0, 0] + [int(fault == "queue")] * 24)
    proof.command.side_effect = ["", "", "e rpl-1 requested", ""]
    if fault == "none":
        assert "fraud" in lab.replay()
    else:
        with pytest.raises(ValueError):
            lab.replay()
    assert "start" in proof.command.call_args.args


def test_permissions(monkeypatch):
    for name in (
        "DOMAIN_BUS_NAME",
        "INGRESS_BUS_NAME",
        "EVENT_LEDGER_TABLE",
        "FRAUD_QUEUE_URL",
        "BILLING_QUEUE_URL",
        "IDEMPOTENCY_TABLE",
        "SCHEMA_REGISTRY_TABLE",
    ):
        monkeypatch.setenv(name, name)
    client = Mock()
    for name, op in [
        ("get_item", "GetItem"),
        ("put_item", "PutItem"),
        ("put_events", "PutEvents"),
        ("receive_message", "ReceiveMessage"),
    ]:
        getattr(client, name).side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}}, op
        )

    def session(role):
        def build(service):
            client.get_caller_identity.return_value = {
                "Arn": f"arn:aws:sts::1:assumed-role/em-{role}-role/x"
            }
            return client

        return Mock(client=build)

    mock = session
    monkeypatch.setattr(proof, "session", mock)
    assert proof.permissions().count("denied") == 15
    for op in ("AssumeRole", "GetItem"):
        with pytest.raises((ClientError, ValueError)):
            proof.deny("fraud", op, client.put_item)
    with pytest.raises(ValueError):
        proof.deny(
            "producer", "PutEvents", lambda: {"Entries": [{"EventId": "allowed"}]}
        )


def test_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(proof, "Live", Mock(side_effect=AssertionError))
    monkeypatch.setattr(proof, "command", lambda *args: "32 passed")
    for service in ("producer", "validator"):
        folder = tmp_path / "services" / service
        folder.mkdir(parents=True)
        (folder / "worker.py").write_text("")
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra/iam.tf").write_text((proof.ROOT / "infra/iam.tf").read_text())
    assert proof.main(root=tmp_path) == 0
    report = next((tmp_path / "docs/evidence").glob("*.md")).read_text()
    assert "Offline" in report and "7 | PASS" in report and report.count("NOT RUN") == 7
    (tmp_path / "services/producer/worker.py").write_text("FRAUD_QUEUE_URL")
    assert proof.main(root=tmp_path) == 1


def test_wrong_identity_is_not_a_pass():
    client = Mock()
    client.return_value.get_caller_identity.return_value = {
        "Arn": "arn:aws:sts::1:assumed-role/em-audit-role/x"
    }
    with pytest.raises(ValueError, match="expected the fraud role"):
        proof.matrix("fraud", client)


def test_denied_entry_from_shared_publisher():
    error = proof.eb_client.PutEventsError([{}], [{"ErrorCode": "AccessDenied"}])
    assert "AccessDenied" in proof.deny(
        "producer", "PutEvents", Mock(side_effect=error)
    )
    throttled = proof.eb_client.PutEventsError([{}], [{"ErrorCode": "Throttling"}])
    with pytest.raises(ValueError):
        proof.deny("producer", "PutEvents", Mock(side_effect=throttled))


def test_extra_producer_grant_fails(tmp_path):
    for service in ("producer", "validator"):
        (tmp_path / "services" / service).mkdir(parents=True)
        (tmp_path / "services" / service / "worker.py").write_text("")
    (tmp_path / "infra").mkdir()
    iam = (proof.ROOT / "infra/iam.tf").read_text()
    (tmp_path / "infra/iam.tf").write_text(iam)
    proof.static(tmp_path)
    (tmp_path / "infra/extra.tf").write_text(
        'resource "aws_iam_role_policy_attachment" "x" {\n  role = "em-producer-role"\n}\n'
    )
    with pytest.raises(ValueError, match="unexpected IAM grants"):
        proof.static(tmp_path)
