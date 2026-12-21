import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_supplied_files():
    schemas = ROOT / "schemas"
    manifest = json.loads((schemas / "manifest.json").read_text())
    assert manifest
    assert (schemas / "_envelope/meta.1.0.json").is_file()
    for event_type, versions in manifest.items():
        for version in versions:
            assert (schemas / event_type / f"{version}.json").is_file()

    cases = json.loads((ROOT / "tests/pattern_cases.json").read_text())
    assert len(cases) == 28
    patterns = ROOT / "infra/patterns"
    assert (patterns / "analytics.json").is_file()
    assert (patterns / "analytics_replay.json").is_file()
    for case in cases:
        assert (patterns / case["pattern"]).is_file()
