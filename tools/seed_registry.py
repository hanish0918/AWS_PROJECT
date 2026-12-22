"""Register immutable event schemas and advance their lifecycle."""

import hashlib
import json
from datetime import UTC, datetime

import click

from shared.aws_clients import client_config, session
from shared.config import require_env
from shared.constants import ACTIVE, DEPRECATED, RETIRED
from tools.check_compat import checked_contracts, version_key


def register(table, contract, caller):
    schema = json.dumps(
        contract["schema"], sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    checksum = hashlib.sha256(schema.encode()).hexdigest()
    item = dict(
        contract,
        schema=schema,
        checksum=checksum,
        createdBy=caller,
        createdAt=datetime.now(UTC).isoformat(),
    )
    key = {name: item[name] for name in ("eventType", "version")}
    label = f"{key['eventType']}@{key['version']}"
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(#type) AND attribute_not_exists(#version)",
            ExpressionAttributeNames={"#type": "eventType", "#version": "version"},
        )
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        existing = table.get_item(Key=key, ConsistentRead=True).get("Item", {})
        if existing.get("checksum") != checksum:
            raise click.ClickException(f"{label} is immutable") from None
        click.echo(f"{label} unchanged")
    else:
        click.echo(f"{label} registered")


def transition(table, event_type, version, status, sunset_date):
    previous = ACTIVE if status == DEPRECATED else DEPRECATED
    values = {":previous": previous, ":status": status}
    update = "SET #status = :status"
    names = {"#status": "status"}
    if sunset_date:
        update += ", #sunset = :date"
        names["#sunset"] = "sunsetDate"
        values[":date"] = sunset_date
    try:
        table.update_item(
            Key={"eventType": event_type, "version": version},
            UpdateExpression=update,
            ConditionExpression="#status = :previous",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        raise click.ClickException(
            f"{event_type}@{version} must be {previous}"
        ) from None
    click.echo(f"{event_type}@{version} {status}")


@click.command()
@click.option("--dry-run", is_flag=True)
@click.option("--set-status", type=click.Choice([DEPRECATED, RETIRED]))
@click.option("--event-type")
@click.option("--version")
@click.option("--sunset-date", type=click.DateTime(formats=["%Y-%m-%d"]))
def main(dry_run, set_status, event_type, version, sunset_date):
    if set_status:
        if not event_type or not version:
            raise click.UsageError("Supply --event-type and --version")
        version_key(version)
        if set_status == DEPRECATED and not sunset_date:
            raise click.UsageError("Deprecation requires --sunset-date")
    elif event_type or version or sunset_date:
        raise click.UsageError("Status options require --set-status")

    contracts = checked_contracts()
    if dry_run:
        if set_status:
            click.echo(f"Would set {event_type}@{version} to {set_status}")
        else:
            for contract in contracts:
                click.echo(
                    f"Would register {contract['eventType']}@{contract['version']}"
                )
        return

    try:
        region, name = require_env("AWS_REGION", "SCHEMA_REGISTRY_TABLE")
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    aws = session(region)
    table = aws.resource("dynamodb", config=client_config()).Table(name)
    if set_status:
        transition(
            table,
            event_type,
            version,
            set_status,
            sunset_date and sunset_date.date().isoformat(),
        )
    else:
        caller = aws.client("sts", config=client_config()).get_caller_identity()["Arn"]
        for contract in contracts:
            register(table, contract, caller)


if __name__ == "__main__":
    main()
