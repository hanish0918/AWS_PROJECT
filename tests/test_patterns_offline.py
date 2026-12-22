import json
from unittest.mock import Mock
from uuid import UUID

import pytest
from jsonschema import validate

from tools.test_patterns import ROOT, run

PATTERNS = ROOT / "infra/patterns"
CASES = json.loads((ROOT / "tests/pattern_cases.json").read_text())


def check_operators(node, path=()):
    if isinstance(node, list):
        for item in node:
            check_operators(item, path)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key == "prefix":
                assert isinstance(value, str) and value
            if key == "exists":
                assert path[-2:] == ("meta", "replayTarget")
                assert value is False
            check_operators(value, path if key == "$or" else (*path, key))


@pytest.mark.parametrize("file", sorted(PATTERNS.glob("*.json")), ids=lambda p: p.stem)
def test_pattern(file):
    pattern = json.loads(file.read_text())
    check_operators(pattern)
    consumer, _, replay = file.stem.partition("_")
    expected = [consumer] if replay else [{"exists": False}]
    nested = pattern.get("detail", {}).get("$or")
    for branch in pattern.get("$or") or nested or [pattern]:
        assert branch.get("detail", branch)["meta"]["replayTarget"] == expected


@pytest.mark.parametrize("mismatch", [False, True])
def test_runner(mismatch, capsys):
    events = Mock()
    results = [{"Result": case["expect"]} for case in CASES]
    if mismatch:
        results[0]["Result"] = not results[0]["Result"]
    events.test_event_pattern.side_effect = results
    assert run(events) == int(mismatch)
    output = capsys.readouterr().out
    assert output.count("FAIL") == int(mismatch)
    assert output.count("PASS") == len(CASES) - int(mismatch)

    schema = json.loads((ROOT / "schemas/_envelope/meta.1.0.json").read_text())
    for case, call in zip(CASES, events.test_event_pattern.call_args_list, strict=True):
        assert case["name"] in output
        assert call.kwargs["EventPattern"] == (PATTERNS / case["pattern"]).read_text()
        event = json.loads(call.kwargs["Event"])
        UUID(event["id"])
        assert event["version"] == "0" and event["resources"] == []
        assert event["account"].isdigit() and len(event["account"]) == 12
        assert event["region"] and event["time"]
        assert event["source"] == case["source"]
        assert event["detail-type"] == case["detail-type"]
        assert event["detail"]["data"] == case["data"]
        meta = event["detail"]["meta"]
        validate(meta, schema)
        assert case["meta"].items() <= meta.items()
        assert meta["schemaVersion"] == case["meta"].get("schemaVersion", "1.0")
