"""Check manifest contracts or compare two JSON Schema files."""

import json
import re
from pathlib import Path

import click
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from shared.constants import ACTIVE, DEPRECATED, RETIRED

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
LOWER = {"minimum", "minLength", "minItems"}
UPPER = {"maximum", "maxLength", "maxItems"}
SUPPORTED = (
    LOWER
    | UPPER
    | {
        "$schema",
        "type",
        "properties",
        "required",
        "items",
        "additionalProperties",
        "pattern",
        "enum",
    }
)


def version_key(version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+", version):
        raise click.BadParameter(f"expected MAJOR.MINOR, got {version}")
    return tuple(map(int, version.split(".")))


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise click.UsageError(str(exc)) from exc


def check_supported(schema, path):
    def unsupported(message):
        click.echo(f"BREAKING {path}: unsupported {message}")
        raise click.exceptions.Exit(3)

    if not isinstance(schema, dict):
        unsupported("boolean schema")
    for key in sorted(schema.keys() - SUPPORTED):
        unsupported(key)
    if isinstance(schema.get("additionalProperties"), dict):
        unsupported("additionalProperties schema")
    if (
        "$schema" in schema
        and schema["$schema"].rstrip("#") != Draft202012Validator.META_SCHEMA["$id"]
    ):
        unsupported("schema dialect")
    for name, child in schema.get("properties", {}).items():
        check_supported(child, f"{path}.{name}")
    if "items" in schema:
        check_supported(schema["items"], path + "[]")


def load_schema(file, path):
    schema = read_json(file)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise click.UsageError(f"{file}: {exc.message}") from exc
    check_supported(schema, path)
    return schema


def compare(old, new, path):
    errors = []

    def breaking(message):
        errors.append(f"BREAKING {path}: {message}")

    def types(schema):
        value = schema.get("type", [])
        return {value} if isinstance(value, str) else set(value)

    if types(old) != types(new):
        breaking("type changed")
    for key in sorted((LOWER | UPPER) & new.keys()):
        default = 0 if key in {"minLength", "minItems"} else None
        previous = old.get(key, default)
        if previous is None or (
            new[key] > previous if key in LOWER else new[key] < previous
        ):
            breaking(f"{key} tightened")
    if new.get("pattern") != old.get("pattern"):
        breaking("pattern changed")
    if old.get("additionalProperties", True) and not new.get(
        "additionalProperties", True
    ):
        breaking("extra properties forbidden")
    if "enum" in new:
        before = old.get("enum")
        after = new["enum"]
        if before is None or any(
            not Draft202012Validator({"enum": after}).is_valid(v) for v in before
        ):
            breaking("enum restricted")
        if before and any(
            not Draft202012Validator({"enum": before}).is_valid(v) for v in after
        ):
            click.echo(
                f"WARNING {path}: enum expanded, consumers must be tolerant readers"
            )
    for name in sorted(set(old.get("required", [])) ^ set(new.get("required", []))):
        errors.append(f"BREAKING {path}.{name}: required membership changed")
    props = new.get("properties", {})
    for name, child in old.get("properties", {}).items():
        if name not in props:
            errors.append(f"BREAKING {path}.{name}: property removed")
        else:
            errors.extend(compare(child, props[name], f"{path}.{name}"))
    if "items" in old or "items" in new:
        errors.extend(compare(old.get("items", {}), new.get("items", {}), path + "[]"))
    return errors


def report(errors):
    for error in errors:
        click.echo(error)
    if errors:
        raise click.exceptions.Exit(1)


def checked_contracts():
    contracts = []
    errors = []
    for event, versions in read_json(SCHEMAS / "manifest.json").items():
        previous = {}
        latest = max(version_key(v)[0] for v in versions)
        for version in sorted(versions, key=version_key):
            major, minor = version_key(version)
            meta = versions[version]
            path = f"{event}@{version}"
            schema = load_schema(SCHEMAS / event / f"{version}.json", path)
            status = meta["status"]
            if status not in (ACTIVE, DEPRECATED, RETIRED) or (
                status == DEPRECATED and not meta.get("sunsetDate")
            ):
                raise click.UsageError(f"{path}: invalid status or missing sunsetDate")
            if status == ACTIVE and major < latest - 1:
                errors.append(f"BREAKING {path}: active major too old")
            if major in previous:
                errors.extend(compare(previous[major], schema, path))
            if status != RETIRED:
                previous[major] = schema
            contracts.append(
                {
                    "eventType": event,
                    "version": version,
                    "major": major,
                    "minor": minor,
                    "status": status,
                    "schema": schema,
                }
            )
            if meta.get("sunsetDate"):
                contracts[-1]["sunsetDate"] = meta["sunsetDate"]
    report(errors)
    return contracts


@click.command()
@click.option("--old", type=click.Path(path_type=Path))
@click.option("--new", type=click.Path(path_type=Path))
def main(old, new):
    if (old is None) != (new is None):
        raise click.UsageError("Supply both --old and --new")
    if old is None:
        checked_contracts()
    else:
        report(compare(load_schema(old, "$"), load_schema(new, "$"), "$"))


if __name__ == "__main__":
    main()
