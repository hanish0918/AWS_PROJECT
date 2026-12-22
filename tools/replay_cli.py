"""Replay a window from the archive or verified events from the ledger."""

import getpass
import hashlib
from datetime import UTC, datetime
from secrets import token_hex

import click

from shared import aws_clients, eb_client, ledger
from shared import constants as c
from shared.config import load_config, require_env
from shared.unwrap_event import event_json, unwrap_event
from tools.trace_cli import query, timestamp

CONSUMER = click.Choice(["fraud", "billing", "audit", "analytics"])


def window(start, end):
    try:
        left, right = timestamp(start), timestamp(end)
    except ValueError:
        raise click.UsageError("Expected ISO timestamps") from None
    if left >= right:
        raise click.UsageError("--from must precede --to")
    return left, right


@click.group()
def cli():
    """Replay events for one consumer."""


@cli.command()
@click.option("--consumer", required=True, type=CONSUMER)
@click.option("--from", "start", required=True)
@click.option("--to", "end", required=True)
@click.option("--name")
def a(consumer, start, end, name):
    """Start an archive replay through the normal rule."""
    if name is None:
        name = f"archive-{consumer}-{token_hex(6)}"
    if (
        not c.RUN_ID.fullmatch(name)
        or name.lower() == "orig"
        or name.lower().startswith(("rpl-", "rsb-"))
    ):
        raise click.UsageError("Invalid or reserved replay name")
    left, right = window(start, end)
    archive, bus, rule = require_env(
        "DOMAIN_ARCHIVE_ARN", "DOMAIN_BUS_ARN", f"{consumer.upper()}_RULE_ARN"
    )
    response = aws_clients.client("events").start_replay(
        ReplayName=name,
        EventSourceArn=archive,
        EventStartTime=left,
        EventEndTime=right,
        Destination={"Arn": bus, "FilterArns": [rule]},
    )
    click.echo(f"{name} {response['State']}")


@cli.command()
@click.argument("name")
def a_status(name):
    """Show an archive replay's current state."""
    result = aws_clients.client("events").describe_replay(ReplayName=name)
    click.echo(f"{name} {result['State']} {result.get('StateReason', '')}".strip())


def candidates(table, event_id, correlation_id, event_type, bounds):
    if event_id:
        return [event_id]
    names = {"#key": "correlationId"}
    values = {":key": correlation_id}
    condition = "#key = :key"
    index = "correlation-index"
    if event_type:
        index = "eventtype-index"
        names = {"#key": "eventType", "#ts": "ts"}
        values = {":key": event_type, ":lo": bounds[0], ":hi": bounds[1]}
        condition += " AND #ts BETWEEN :lo AND :hi"
    rows = query(
        table,
        IndexName=index,
        KeyConditionExpression=condition,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )
    return dict.fromkeys(row["eventId"] for row in rows)


def verified(table, key, consumer, source_run, only_failed, now):
    def read(stage, run, **parts):
        row = table.get_item(
            Key=ledger.ledger_key(key, stage, run, **parts), ConsistentRead=True
        ).get("Item", {})
        return row if row.get("expiresAt", now + 1) > now else {}

    publications = query(table, **ledger.stage_query(key, c.PUBLISHED))
    published = max(
        (
            row
            for row in publications
            if (source_run is None or row["runId"] == source_run)
            and row.get("expiresAt", now + 1) > now
        ),
        key=lambda row: row["ts"],
        default=None,
    )
    if not published:
        raise ValueError("no unexpired publication")
    run = published["runId"]
    if (
        only_failed
        and read(c.CONSUMED, run, consumer=consumer).get("failureStatus") != c.FAILED
    ):
        return None
    item = read(c.INGESTED, run)
    body = item.get("rawPayload")
    if (
        item.get("rawPayloadOmitted")
        or not isinstance(body, str)
        or hashlib.sha256(body.encode()).hexdigest() != published.get("payloadSha256")
    ):
        raise ValueError("missing payload or checksum mismatch")
    event = unwrap_event({"Body": body})
    if event.event_id != key or event.run_id != run:
        raise ValueError("payload identity mismatch")
    return event, item["ts"]


@cli.command()
@click.option("--consumer", required=True, type=CONSUMER)
@click.option("--event-id")
@click.option("--correlation-id")
@click.option("--event-type")
@click.option("--from", "start")
@click.option("--to", "end")
@click.option("--source-run")
@click.option("--only-failed", is_flag=True)
@click.option("--dry-run", is_flag=True)
@click.option("--yes", is_flag=True)
@click.option("--max-events", type=click.IntRange(min=1), default=100)
def b(
    consumer,
    event_id,
    correlation_id,
    event_type,
    start,
    end,
    source_run,
    only_failed,
    dry_run,
    yes,
    max_events,
):
    """Plan and publish verified ledger events."""
    if (
        sum(map(bool, (event_id, correlation_id, event_type))) != 1
        or bool(start) != bool(event_type)
        or bool(end) != bool(event_type)
    ):
        raise click.UsageError(
            "Choose --event-id, --correlation-id or --event-type with --from and --to"
        )
    bounds = (
        tuple(map(ledger.iso_timestamp, window(start, end))) if event_type else None
    )
    cfg = load_config(
        "EVENT_LEDGER_TABLE", "DOMAIN_BUS_NAME", f"{consumer.upper()}_RULE_ARN"
    )
    db = aws_clients.session().resource("dynamodb", config=aws_clients.client_config())
    table = db.Table(cfg.resources["EVENT_LEDGER_TABLE"])
    ids = candidates(table, event_id, correlation_id, event_type, bounds)
    if len(ids) > max_events:
        raise click.UsageError(
            f"{len(ids)} candidates exceed --max-events {max_events}"
        )
    plan = []
    for key in ids:
        try:
            result = verified(
                table,
                key,
                consumer,
                source_run,
                only_failed,
                datetime.now(UTC).timestamp(),
            )
            if not result:
                continue
            event, ts = result
            if (correlation_id and event.correlation_id != correlation_id) or (
                event_type
                and (
                    event.detail_type != event_type or not bounds[0] <= ts <= bounds[1]
                )
            ):
                continue
            plan.append(event)
        except ValueError as exc:
            click.echo(f"Warning: skipping {key}: {exc}", err=True)
    click.echo(f"Plan: {len(plan)} event(s) for {consumer}")
    for event in plan:
        click.echo(f"{event.event_id} {event.detail_type} from {event.run_id}")
    if dry_run or not plan or not (yes or click.confirm("Publish?")):
        return
    client = aws_clients.client("events")
    batch = token_hex(8)
    selection = (
        {"eventId": event_id}
        if event_id
        else {"correlationId": correlation_id}
        if correlation_id
        else {"eventType": event_type, "from": bounds[0], "to": bounds[1]}
    )
    for event in plan:
        now = datetime.now(UTC)
        replay = f"rpl-{now:%Y%m%dT%H%M%SZ}-{token_hex(3)}"
        event.meta.pop(c.RESUBMIT_ID, None)
        event.meta.update(
            replayTarget=consumer, replayId=replay, replaySourceRun=event.run_id
        )
        eb_client.put_events(
            client,
            [
                {
                    "EventBusName": cfg.resources["DOMAIN_BUS_NAME"],
                    "Source": event.source,
                    "DetailType": event.detail_type,
                    "Detail": event_json(event.raw["detail"]),
                }
            ],
        )
        table.put_item(
            **ledger.put_stage(
                event.event_id,
                c.REPLAY,
                replay,
                now,
                cfg.ledger_ttl_days,
                detail_type=event.detail_type,
                correlation_id=event.correlation_id,
                consumer=consumer,
                mode="B",
                requestedBy=getpass.getuser(),
                selection=selection,
                batchId=batch,
                replaySourceRun=event.run_id,
            )
        )
        click.echo(f"{event.event_id} {replay} requested")


if __name__ == "__main__":
    cli()
