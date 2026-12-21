import pytest

from shared.unwrap_event import EnvelopeError, event_json, unwrap_event


@pytest.fixture
def raw():
    return {
        "id": "b",
        "time": "now",
        "source": "acme.orders",
        "detail-type": "order.created",
        "detail": {
            "meta": {"eventId": "e", "correlationId": "c"},
            "data": {"name": "é"},
        },
    }


def unwrap(raw):
    return unwrap_event({"Body": event_json(raw), "MessageId": "m"})


def test_wrapper(raw):
    assert event_json(raw["detail"]["data"]) == '{"name":"é"}'
    event = unwrap(raw)
    assert (
        event.raw == raw
        and event.meta == raw["detail"]["meta"]
        and event.data == {"name": "é"}
    )
    assert (event.source, event.detail_type, event.eb_id, event.time) == (
        "acme.orders",
        "order.created",
        "b",
        "now",
    )
    assert (event.event_id, event.correlation_id, event.run_id) == ("e", "c", "orig")
    assert event.body_size == len(event_json(raw).encode())
    raw["detail"]["meta"]["resubmitId"] = "rsb"
    assert unwrap(raw).run_id == "rsb"
    raw["replay-name"] = "archive"
    assert unwrap(raw).run_id == "archive"
    raw["detail"]["meta"]["replayId"] = "r" * 64
    assert unwrap(raw).run_id == "r" * 64


@pytest.mark.parametrize("body", [None, "{", "[]", "null", "NaN", "{}"])
def test_bad_body(body):
    with pytest.raises(EnvelopeError) as exc:
        unwrap_event({"Body": body, "MessageId": "m"})
    assert exc.value.code == "ENVELOPE_INVALID" and exc.value.reasons
    assert exc.value.event_id == "sqs-m"


@pytest.mark.parametrize(
    "token",
    [
        "NaN",
        "Infinity",
        "-Infinity",
        "1e309",
        "-1E309",
        "1e-324",
        "-0.01E-999",
        "0." + "0" * 400 + "1",
    ],
)
def test_invalid_number_in_nested_data(raw, token):
    body = event_json(raw).replace('"é"', f"[{token}]")
    with pytest.raises(EnvelopeError) as exc:
        unwrap_event({"Body": body, "MessageId": "m"})
    assert exc.value.code == "ENVELOPE_INVALID"
    assert exc.value.event_id == "e" and exc.value.correlation_id == "c"


@pytest.mark.parametrize(
    "field,expected",
    [
        ("eventId", ("eb-b", None, "first")),
        ("correlationId", ("eb-b", None, "first")),
        ("resubmitId", ("e", "c", "orig")),
    ],
)
def test_unsafe_number_as_id_uses_existing_fallback(raw, field, expected):
    meta = raw["detail"]["meta"]
    meta["resubmitId"] = "first"
    meta[field] = "unsafe"
    body = event_json(raw).replace('"unsafe"', "1e309")
    with pytest.raises(EnvelopeError) as exc:
        unwrap_event({"Body": body, "MessageId": "m"})
    error = exc.value
    assert error.code == "ENVELOPE_INVALID"
    assert (error.event_id, error.correlation_id, error.run_id) == expected


@pytest.mark.parametrize("token", ["0e-999", "-0.000E+999", "5e-324", "-1.2e308"])
def test_representable_number(raw, token):
    body = event_json(raw).replace('"é"', token)
    assert unwrap_event({"Body": body}).data["name"] == float(token)


@pytest.mark.parametrize("field", ["source", "detail-type", "detail", "meta", "data"])
@pytest.mark.parametrize("value", [None, [], 42])
def test_bad_shape(raw, field, value):
    parent = raw["detail"] if field in ("meta", "data") else raw
    if value is None:
        del parent[field]
    else:
        parent[field] = value
    with pytest.raises(EnvelopeError, match=field):
        unwrap(raw)


@pytest.mark.parametrize(
    "field", ["eventId", "correlationId", "replayId", "replay-name", "resubmitId"]
)
@pytest.mark.parametrize("value", [None, [], "", "bad#id", "a\n", "é", "x" * 129])
def test_invalid_ids(raw, field, value):
    parent = raw if field == "replay-name" else raw["detail"]["meta"]
    parent[field] = value
    with pytest.raises(EnvelopeError) as exc:
        unwrap(raw)
    error = exc.value
    assert error.code == "ENVELOPE_INVALID" and error.run_id == "orig"
    if field in ("eventId", "correlationId"):
        assert error.event_id == "eb-b" and error.correlation_id is None
    else:
        assert error.event_id == "e"


def test_size(raw):
    limit = 240 * 1024
    raw["detail"]["data"]["fill"] = ""
    raw["detail"]["data"]["fill"] = "x" * (limit - len(event_json(raw).encode()))
    assert unwrap(raw).body_size == limit
    for body in (event_json(raw) + " ", "é" * (limit // 2 + 1)):
        with pytest.raises(EnvelopeError) as exc:
            unwrap_event({"Body": body, "MessageId": "m"})
        assert exc.value.code == "PAYLOAD_TOO_LARGE"


def test_id_boundaries(raw):
    meta = raw["detail"]["meta"]
    meta["correlationId"] = "c" * 128
    assert unwrap(raw).correlation_id == meta["correlationId"]
    meta["replayId"] = "r" * 65
    with pytest.raises(EnvelopeError) as exc:
        unwrap(raw)
    assert exc.value.correlation_id == meta["correlationId"]
    assert exc.value.run_id == "orig"
