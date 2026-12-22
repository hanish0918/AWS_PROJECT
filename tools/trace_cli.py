"""Read event timelines or open failures without fetching payloads."""

from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import itemgetter

import click

from shared import aws_clients, ledger
from shared import constants as c
from shared.config import require_env
from shared.unwrap_event import event_json

FIELDS = [
    "eventId",
    "stage",
    "runId",
    "ts",
    "status",
    "correlationId",
    "detailType",
    "producedAt",
    "errorCode",
    "errorDetail",
    "lastError",
    "resolvedByRun",
]


def query(table, **args):
    while True:
        page = table.query(**args)
        yield from page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def rows(table, event_id, correlation_id, failures, since):
    if failures:
        for status in (c.REJECTED, c.FAILED):
            condition = "#s = :s"
            names = {"#s": "failureStatus"}
            values = {":s": status}
            if since:
                condition += " AND #t >= :t"
                names["#t"] = "failureTimestamp"
                values[":t"] = ledger.iso_timestamp(since)
            for row in query(
                table,
                IndexName="failure-index",
                KeyConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            ):
                yield dict(row, ts=row["failureTimestamp"], status=status)
        return

    ids = [event_id]
    if correlation_id:
        matches = query(
            table,
            IndexName="correlation-index",
            KeyConditionExpression="#c = :c",
            ExpressionAttributeNames={"#c": "correlationId", "#id": "eventId"},
            ExpressionAttributeValues={":c": correlation_id},
            ProjectionExpression="#id",
        )
        ids = dict.fromkeys(row["eventId"] for row in matches)
    names = {"#" + field: field for field in FIELDS}
    for key in ids:
        yield from query(
            table,
            KeyConditionExpression="#eventId = :id",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues={":id": key},
            ProjectionExpression=", ".join(names),
        )


def timestamp(value):
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def timelines(items):
    groups = []
    ordered = sorted(items, key=itemgetter("eventId", "runId", "ts"))
    for (event, run), stages in groupby(ordered, itemgetter("eventId", "runId")):
        group = {"eventId": event, "runId": run, "stages": []}
        previous = produced = None
        for row in stages:
            current = timestamp(row["ts"])
            if row.get("producedAt"):
                try:
                    produced = timestamp(row["producedAt"])
                except ValueError:
                    pass  # The envelope allows arbitrary strings here.
            row["deltaMs"] = (
                (current - previous) // timedelta(milliseconds=1) if previous else 0
            )
            group["stages"].append(row)
            previous = current
        if produced:
            group["latencyMs"] = (previous - produced) // timedelta(milliseconds=1)
        groups.append(group)
    return groups


@click.command()
@click.option("--event-id")
@click.option("--correlation-id")
@click.option("--failures", is_flag=True)
@click.option("--since", metavar="ISO")
@click.option("--json", "as_json", is_flag=True)
def cli(event_id, correlation_id, failures, since, as_json):
    if sum(map(bool, (event_id, correlation_id, failures))) != 1:
        raise click.UsageError(
            "Choose one of --event-id, --correlation-id or --failures"
        )
    if since is not None:
        if not failures:
            raise click.UsageError("--since requires --failures")
        try:
            since = timestamp(since)
        except ValueError:
            raise click.BadParameter(
                "Expected ISO timestamp", param_hint="--since"
            ) from None
    (name,) = require_env("EVENT_LEDGER_TABLE")
    db = aws_clients.session().resource("dynamodb", config=aws_clients.client_config())
    groups = timelines(rows(db.Table(name), event_id, correlation_id, failures, since))
    if as_json:
        click.echo(event_json(groups))
        return
    for group in groups:
        click.echo(f"eventId={group['eventId']} runId={group['runId']}")
        for row in group["stages"]:
            extra = " ".join(
                f"{k}={row[k]}"
                for k in ("errorCode", "errorDetail", "lastError", "resolvedByRun")
                if k in row
            )
            click.echo(
                f"{row['ts']} {row['stage']} {row['status']} +{row['deltaMs']}ms {extra}".rstrip()
            )
        if "latencyMs" in group:
            click.echo(f"latencyMs={group['latencyMs']}")


if __name__ == "__main__":
    cli()
