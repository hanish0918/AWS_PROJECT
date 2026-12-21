import math
from datetime import UTC, datetime
from uuid import uuid4

import click
from botocore.exceptions import BotoCoreError, ClientError

from shared import aws_clients, eb_client
from shared.config import require_env
from shared.constants import MAX_EVENT_BYTES, SOURCES
from shared.unwrap_event import event_json

TYPES = {
    "order": "order.created",
    "payment": "payment.captured",
    "inventory": "inventory.reserved",
}
SCENARIOS = (
    "bad-envelope",
    "unknown-type",
    "unknown-version",
    "retired-version",
    "schema-violation",
    "oversize",
    "wrong-source",
)


def make_event(
    kind="order", version="1.0", amount=1250.0, fail_consumer=None, scenario=None
):
    event_type = TYPES[kind]
    source = SOURCES[event_type]
    meta = {
        "eventId": str(uuid4()),
        "correlationId": str(uuid4()),
        "causationId": None,
        "schemaVersion": version,
        "producedAt": datetime.now(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "producer": f"{kind}-service",
    }
    data = {"orderId": "o-1"}
    money = {"amount": amount, "currency": "INR"}
    if kind == "inventory":
        data.update(reservationId="r-1", sku="SKU-1", quantity=1)
    elif kind == "payment":
        data.update(paymentId="p-1", **money)
    else:
        data.update(
            customerId="c-1",
            region="APAC",
            customerTier="gold",
            items=[{"sku": "SKU-1", "quantity": 1}],
        )
        if version == "2.0":
            data["money"] = money
        else:
            data.update(money)
        if version == "1.1":
            data["couponCode"] = "SAVE10"
    if fail_consumer:
        data["simulateFailConsumer"] = fail_consumer

    match scenario:
        case "bad-envelope":
            del meta["producer"]
        case "unknown-type":
            event_type = "order.unknown"
        case "unknown-version":
            meta["schemaVersion"] = "9.9"
        case "retired-version":
            meta["schemaVersion"] = "0.9"
        case "schema-violation":
            del data["orderId"]
        case "oversize":
            # ASCII padding alone fills the intake limit. The order adds a few hundred bytes.
            data["padding"] = "x" * MAX_EVENT_BYTES
        case "wrong-source":
            source = SOURCES["payment.captured"]
    return source, event_type, {"meta": meta, "data": data}


def publish(events):
    try:
        (bus,) = require_env("INGRESS_BUS_NAME")
        entries = [
            {
                "EventBusName": bus,
                "Source": source,
                "DetailType": event_type,
                "Detail": event_json(detail),
            }
            for source, event_type, detail in events
        ]
        eb_client.put_events(aws_clients.client("events"), entries)
    except (BotoCoreError, ClientError, eb_client.PutEventsError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    for _, _, detail in events:
        meta = detail["meta"]
        click.echo(f"eventId={meta['eventId']} correlationId={meta['correlationId']}")


@click.group()
def cli():
    """Publish sample events to ingress."""


@cli.command()
@click.option("--type", "kind", type=click.Choice(TYPES), required=True)
@click.option("--version", default="1.0", show_default=True)
@click.option(
    "--amount", type=click.FloatRange(min=0), default=1250.0, show_default=True
)
@click.option("--count", type=click.IntRange(min=1), default=1)
@click.option("--fail-consumer", metavar="NAME")
def send(kind, version, amount, count, fail_consumer):
    """Send valid orders, payments or inventory reservations."""
    if version != "1.0" and not (kind == "order" and version in ("1.1", "2.0")):
        raise click.BadParameter(
            f"unsupported version for {kind}", param_hint="--version"
        )
    if not math.isfinite(amount):
        raise click.BadParameter("must be finite", param_hint="--amount")
    publish([make_event(kind, version, amount, fail_consumer) for _ in range(count)])


@cli.command()
@click.option("--scenario", type=click.Choice((*SCENARIOS, "all")), required=True)
def bad(scenario):
    """Send a rejection case or all seven, including wrong-source."""
    cases = SCENARIOS if scenario == "all" else [scenario]
    publish([make_event(scenario=case) for case in cases])


if __name__ == "__main__":
    cli()
