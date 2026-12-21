import hashlib
import json
from copy import deepcopy
from datetime import datetime

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws

from tools import check_compat as compat
from tools import seed_registry as seed

ORDER = compat.SCHEMAS / "order.created"
KEY = {"eventType": "order.created", "version": "1.1"}
STATUS = ["--event-type", "order.created", "--version", "1.1", "--set-status"]
DEPRECATE = [*STATUS, "DEPRECATED", "--sunset-date", "2027-04-30"]
RETIRE = [*STATUS, "RETIRED"]


def run(command, args=(), code=0):
    result = CliRunner().invoke(command, args)
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def pair(tmp_path, old, new, code):
    a, b = tmp_path / "1.1.json", tmp_path / "1.2.json"
    a.write_text(json.dumps(old))
    b.write_text(json.dumps(new))
    return run(compat.main, ["--old", str(a), "--new", str(b)], code)


def test_modes():
    run(compat.main)
    run(
        compat.main,
        ["--old", str(ORDER / "1.0.json"), "--new", str(ORDER / "1.1.json")],
    )
    run(compat.main, ["--old", "alone"], 2)


@pytest.mark.parametrize(
    "change,path",
    [
        (lambda s: s["properties"].pop("couponCode"), "couponCode"),
        (lambda s: s["properties"]["amount"].update(type="integer"), "amount"),
        (lambda s: s["required"].append("couponCode"), "couponCode"),
        (lambda s: s["required"].remove("region"), "region"),
        (
            lambda s: s["properties"]["items"]["items"]["properties"][
                "quantity"
            ].update(minimum=2),
            "items[].quantity",
        ),
        (lambda s: s["properties"]["customerTier"]["enum"].pop(), "customerTier"),
    ],
)
def test_breaking_minor(tmp_path, change, path):
    old = json.loads((ORDER / "1.1.json").read_text())
    new = deepcopy(old)
    change(new)
    assert f"BREAKING $.{path}:" in pair(tmp_path, old, new, 1)


@pytest.mark.parametrize(
    "bound", ["minimum", "minLength", "minItems", "maximum", "maxLength", "maxItems"]
)
def test_bounds(tmp_path, bound):
    loose, tight = {bound: 1}, {bound: 2}
    if bound.startswith("max"):
        loose, tight = tight, loose
    pair(tmp_path, loose, tight, 1)
    pair(tmp_path, tight, loose, 0)
    pair(tmp_path, {}, tight, 1)
    pair(tmp_path, tight, {}, 0)


def test_other_changes(tmp_path):
    pair(tmp_path, {"pattern": "a"}, {"pattern": "b"}, 1)
    pair(tmp_path, {"additionalProperties": True}, {"additionalProperties": False}, 1)
    pair(tmp_path, {}, {"properties": {"x": {}}, "required": ["x"]}, 1)
    assert "WARNING $:" in pair(tmp_path, {"enum": ["a"]}, {"enum": ["a", "b"]}, 0)


@pytest.mark.parametrize(
    "unknown",
    [
        {"oneOf": [{}]},
        {"$ref": "#"},
        {"if": {}},
        {"not": {}},
        {"additionalProperties": {}},
        False,
    ],
)
def test_unsupported_even_inside_new_property(tmp_path, unknown):
    assert "unsupported" in pair(
        tmp_path, {}, {"properties": {"new": {"items": unknown}}}, 3
    )


def manifest(tmp_path, monkeypatch, versions):
    monkeypatch.setattr(compat, "SCHEMAS", tmp_path)
    (tmp_path / "example").mkdir()
    entries = {}
    for version, (status, schema) in versions.items():
        entries[version] = {"status": status}
        if status == "DEPRECATED":
            entries[version]["sunsetDate"] = "2027-04-30"
        (tmp_path / "example" / f"{version}.json").write_text(json.dumps(schema))
    (tmp_path / "manifest.json").write_text(json.dumps({"example": entries}))


def test_numeric_order_and_preflight(tmp_path, monkeypatch):
    manifest(
        tmp_path,
        monkeypatch,
        {
            "1.10": ("ACTIVE", {}),
            "1.2": ("DEPRECATED", {"properties": {"x": {}}}),
            "1.3": ("RETIRED", {"properties": {"x": {}}}),
        },
    )
    monkeypatch.setattr(
        seed, "session", lambda region: pytest.fail("preflight must run first")
    )
    for command in (compat.main, seed.main):
        assert "BREAKING example@1.10.x" in run(command, code=1)


def test_active_majors(tmp_path, monkeypatch):
    manifest(tmp_path, monkeypatch, {v: ("ACTIVE", {}) for v in ("1.0", "2.0", "3.0")})
    assert "major too old" in run(compat.main, code=1)


def test_offline_preview_and_config(monkeypatch):
    for name in ("AWS_REGION", "SCHEMA_REGISTRY_TABLE"):
        monkeypatch.delenv(name, raising=False)
    assert run(seed.main, ["--dry-run"]).count("Would register") == 6
    assert "RETIRED" in run(seed.main, [*RETIRE, "--dry-run"])
    assert "AWS_REGION, SCHEMA_REGISTRY_TABLE" in run(seed.main, code=1)


@pytest.mark.parametrize(
    "args",
    [
        STATUS + ["DEPRECATED"],
        STATUS + ["ACTIVE"],
        ["--set-status", "RETIRED"],
        ["--version", "1.0"],
        [*RETIRE, "--sunset-date", "invalid"],
    ],
)
def test_status_usage(args):
    run(seed.main, args, 2)


@pytest.fixture
def table(monkeypatch):
    region = "ap-south-1"
    monkeypatch.setenv("AWS_REGION", region)
    monkeypatch.setenv("SCHEMA_REGISTRY_TABLE", "test-registry")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        table = boto3.resource("dynamodb", region_name=region).create_table(
            TableName="test-registry",
            KeySchema=[
                {"AttributeName": "eventType", "KeyType": "HASH"},
                {"AttributeName": "version", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": k, "AttributeType": "S"} for k in KEY
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        assert run(seed.main).count("registered") == 6
        yield table


def test_seed_immutable(table):
    assert table.scan()["Count"] == 6
    item = table.get_item(Key=KEY)["Item"]
    schema = json.dumps(
        json.loads((ORDER / "1.1.json").read_text()),
        sort_keys=True,
        separators=(",", ":"),
    )
    assert item["schema"] == schema
    assert item["checksum"] == hashlib.sha256(schema.encode()).hexdigest()
    assert (item["major"], item["minor"], item["status"]) == (1, 1, "ACTIVE")
    assert "sunsetDate" not in item
    assert datetime.fromisoformat(item["createdAt"]).tzinfo
    assert (
        item["createdBy"]
        == boto3.client("sts", region_name="ap-south-1").get_caller_identity()["Arn"]
    )
    assert (
        table.get_item(Key=dict(KEY, version="0.9"))["Item"]["sunsetDate"]
        == "2026-06-30"
    )
    assert run(seed.main).count("unchanged") == 6
    with pytest.raises(seed.click.ClickException, match="immutable"):
        seed.register(table, dict(KEY, schema={"type": "string"}), "another")
    assert table.get_item(Key=KEY)["Item"] == item


def test_lifecycle(table):
    original = table.get_item(Key=KEY)["Item"]
    run(seed.main, RETIRE, 1)
    run(seed.main, DEPRECATE)
    expected = dict(original, status="DEPRECATED", sunsetDate="2027-04-30")
    assert table.get_item(Key=KEY)["Item"] == expected
    run(seed.main, RETIRE)
    run(seed.main, DEPRECATE, 1)
    run(seed.main)
    assert table.get_item(Key=KEY)["Item"] == dict(expected, status="RETIRED")


def test_invalid_inputs(tmp_path, monkeypatch):
    pair(tmp_path, {}, {"type": "typo"}, 2)
    run(seed.main, [*STATUS[:3], "1", "--set-status", "RETIRED"], 2)
    manifest(tmp_path, monkeypatch, {"1.0": ("UNKNOWN", {})})
    run(compat.main, code=2)


def test_new_baseline_still_checked(tmp_path, monkeypatch):
    manifest(tmp_path, monkeypatch, {"1.0": ("ACTIVE", {"allOf": [{}]})})
    assert "unsupported allOf" in run(seed.main, ["--dry-run"], 3)


def test_utf8_registration(table):
    key = dict(KEY, version="1.2")
    seed.register(table, dict(key, schema={"enum": ["café"]}), "test")
    item = table.get_item(Key=key)["Item"]
    assert item["schema"] == '{"enum":["café"]}'
    assert item["checksum"] == hashlib.sha256(item["schema"].encode()).hexdigest()
