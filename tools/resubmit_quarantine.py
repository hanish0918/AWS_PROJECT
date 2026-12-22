"""Preview or resubmit quarantined wrappers. Only the validator resolves failures."""

import getpass
import json
from datetime import UTC, datetime
from secrets import token_hex

import click

from shared import aws_clients, ledger
from shared import constants as c
from shared.config import load_config
from shared.unwrap_event import checked_float, event_json, unwrap_event


def merge_patch(target, patch):
    if not isinstance(patch, dict):
        return patch
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def resubmit(sqs, table, cfg, record, patch, execute):
    if record["originalBodyTruncated"]:
        raise ValueError("Truncated original body")
    now = datetime.now(UTC)
    run = f"rsb-{now:%Y%m%dT%H%M%SZ}-{token_hex(3)}"
    raw = json.loads(
        record["originalBody"], parse_float=checked_float, parse_constant=checked_float
    )
    detail = raw["detail"]
    if patch is not None:
        detail["data"] = merge_patch(detail.get("data"), patch)
    detail["meta"][c.RESUBMIT_ID] = run
    body = event_json(raw)
    event = unwrap_event({"Body": body})
    if event.event_id != record["ledgerEventId"] or event.run_id != run:
        raise ValueError("Event or run mismatch")
    entry = ledger.put_stage(
        event.event_id,
        c.RESUBMIT,
        run,
        now,
        cfg.ledger_ttl_days,
        detail_type=event.detail_type,
        correlation_id=event.correlation_id,
        patchApplied=patch is not None,
        requestedBy=getpass.getuser(),
        originalErrorCode=record["errorCode"],
    )
    summary = f"{event.event_id} {record['errorCode']} {run}"
    if not execute:
        click.echo("Dry run " + summary)
        return
    sqs.send_message(
        QueueUrl=cfg.resources["INTAKE_QUEUE_URL"],
        MessageBody=body,
        MessageAttributes={
            c.RECOVERY_ORIGIN: {"DataType": "String", "StringValue": c.RESUBMIT_ORIGIN}
        },
    )
    table.put_item(**entry)
    click.echo("Resubmitted " + summary)


@click.command()
@click.option("--execute", is_flag=True)
@click.option("--event-id")
@click.option("--error-code")
@click.option(
    "--max", "limit", type=click.IntRange(min=1), default=10, show_default=True
)
@click.option("--patch", type=click.File("r", encoding="utf-8"))
def cli(execute, event_id, error_code, limit, patch):
    if patch:
        try:
            patch = json.load(
                patch, parse_float=checked_float, parse_constant=checked_float
            )
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="--patch") from exc
        if not isinstance(patch, dict):
            raise click.BadParameter(
                "detail.data must remain an object", param_hint="--patch"
            )
    cfg = load_config("QUARANTINE_QUEUE_URL", "INTAKE_QUEUE_URL", "EVENT_LEDGER_TABLE")
    url = cfg.resources["QUARANTINE_QUEUE_URL"]
    sqs = aws_clients.client("sqs")
    table = None
    if execute:
        db = aws_clients.session().resource(
            "dynamodb", config=aws_clients.client_config()
        )
        table = db.Table(cfg.resources["EVENT_LEDGER_TABLE"])
    # Hold skipped messages until polling ends so a filter cannot loop on them.
    held = {}
    refused = 0
    repeated = False
    try:
        while limit and not repeated:
            messages = sqs.receive_message(
                QueueUrl=url, MaxNumberOfMessages=min(10, limit), WaitTimeSeconds=1
            ).get("Messages", [])
            if not messages:
                break
            for msg in messages:
                key = msg["MessageId"]
                if key in held:
                    held[key] = msg["ReceiptHandle"]
                    repeated = True
                    continue
                held[key] = msg["ReceiptHandle"]
                try:
                    record = json.loads(msg["Body"])
                    if event_id is not None and record["ledgerEventId"] != event_id:
                        continue
                    if error_code is not None and record["errorCode"] != error_code:
                        continue
                    limit -= 1
                    resubmit(sqs, table, cfg, record, patch, execute)
                except (KeyError, TypeError, ValueError) as exc:
                    click.echo(f"Refused {msg['MessageId']}: {exc}", err=True)
                    refused += 1
                    continue
                if execute:
                    sqs.delete_message(QueueUrl=url, ReceiptHandle=held[key])
                    del held[key]
    finally:
        for handle in held.values():
            sqs.change_message_visibility(
                QueueUrl=url, ReceiptHandle=handle, VisibilityTimeout=0
            )
    if refused:
        raise click.ClickException(f"Refused {refused} message(s)")


if __name__ == "__main__":
    cli()
