from unittest.mock import Mock, call

import pytest

from shared import eb_client as eb


def entry(value):
    return {"Source": "s", "DetailType": "t", "Detail": str(value)}


def success(Entries):
    return {
        "FailedEntryCount": 0,
        "Entries": [{"EventId": e["Detail"]} for e in Entries],
    }


def test_batches():
    client = Mock()
    client.put_events.side_effect = success
    assert eb.put_events(client, []) == []
    entries = [entry(i) for i in range(11)] + [
        entry("é" * (125 * 1024)),
        entry("small"),
    ]
    assert eb.put_events(client, entries) == success(entries)["Entries"]
    assert client.put_events.call_args_list == [
        call(Entries=entries[:10]),
        call(Entries=entries[10:11]),
        call(Entries=entries[11:12]),
        call(Entries=entries[12:]),
    ]


def test_permanent_limit():
    client = Mock()
    client.put_events.side_effect = success
    large = dict(entry("é" * (128 * 1024 - 9)), Resources=["ab"], Time="time")
    with pytest.raises(eb.EntryTooLarge):
        eb.put_events(client, [entry("small")] * 11 + [large])
    client.put_events.assert_not_called()
    large["Resources"] = ["a"]
    assert eb.put_events(client, [large]) == success([large])["Entries"]


@pytest.fixture
def delay(monkeypatch):
    jitter = Mock(return_value=0.1)
    monkeypatch.setattr(eb.random, "uniform", jitter)
    monkeypatch.setattr(eb.time, "sleep", Mock())
    return jitter


def test_retry(delay):
    client = Mock()
    entries = [entry(0), entry(1), entry(2)]
    response = success(entries)
    response["FailedEntryCount"] = 1
    response["Entries"][1] = {"ErrorCode": "InternalFailure"}
    client.put_events.side_effect = [response, success(entries[1:2])]
    assert eb.put_events(client, entries) == success(entries)["Entries"]
    assert client.put_events.call_args_list == [
        call(Entries=entries),
        call(Entries=entries[1:2]),
    ]
    delay.assert_called_once_with(0, 0.2)
    eb.time.sleep.assert_called_once_with(0.1)


def test_exhausted(delay):
    client = Mock()
    client.put_events.return_value = {
        "FailedEntryCount": 1,
        "Entries": [{"ErrorCode": "ThrottlingException"}],
    }
    with pytest.raises(eb.PutEventsError) as exc:
        eb.put_events(client, [entry(1)])
    assert exc.value.failed_entries == [entry(1)]
    assert client.put_events.call_count == 5
    assert delay.call_args_list == [call(0, cap) for cap in (0.2, 0.4, 0.8, 1.6)]
