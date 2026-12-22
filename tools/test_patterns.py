"""Human-run EventBridge pattern checks. No events are published."""

import json
import os
from pathlib import Path
from uuid import uuid4

import boto3

ROOT = Path(__file__).resolve().parents[1]
REGION = os.environ.get("AWS_REGION", "ap-south-1")


def build_event(case):
    timestamp = "2026-12-21T10:00:00Z"
    return {
        "version": "0",
        "id": str(uuid4()),
        "account": "123456789012",
        "time": timestamp,
        "region": REGION,
        "resources": [],
        "source": case["source"],
        "detail-type": case["detail-type"],
        "detail": {
            "meta": {
                "eventId": str(uuid4()),
                "schemaVersion": "1.0",
                "correlationId": case["name"],
                "causationId": None,
                "producedAt": timestamp,
                "producer": "pattern-tester",
                **case["meta"],
            },
            "data": case["data"],
        },
    }


def run(events):
    cases = json.loads((ROOT / "tests/pattern_cases.json").read_text())
    print(f"{'Case':24} {'Expected':9} {'Actual':9} Status")
    failed = False
    for case in cases:
        pattern = ROOT / "infra/patterns" / case["pattern"]
        actual = events.test_event_pattern(
            EventPattern=pattern.read_text(),
            Event=json.dumps(
                build_event(case), ensure_ascii=False, separators=(",", ":")
            ),
        )["Result"]
        expected = case["expect"]
        passed = actual == expected
        print(
            f"{case['name']:24} {expected!s:9} {actual!s:9} {'PASS' if passed else 'FAIL'}"
        )
        failed |= not passed
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(run(boto3.client("events", region_name=REGION)))
