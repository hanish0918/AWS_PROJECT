"""Build DynamoDB Table arguments without reading or writing the ledger."""

from datetime import UTC, datetime

from shared import constants as c
from shared.unwrap_event import valid_id


def iso_timestamp(now: datetime) -> str:
    return now.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ttl(now: datetime, days: int) -> dict:
    return {"expiresAt": int(now.timestamp()) + days * 86400} if days else {}


def stage_name(stage, run_id=c.ORIGINAL, *, consumer=None, epoch_ms=None):
    if not isinstance(run_id, str) or not c.RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid run id")
    if stage == c.CONSUMED:
        if not valid_id(consumer):
            raise ValueError("Invalid consumer")
        return f"{stage}#{consumer}#{run_id}"
    if stage == c.DUPLICATE:
        if epoch_ms is None:
            raise ValueError("Missing duplicate timestamp")
        return f"{stage}#{run_id}#{epoch_ms}"
    return f"{stage}#{run_id}"


def ledger_key(event_id, stage, run_id=c.ORIGINAL, **parts):
    if not valid_id(event_id):
        raise ValueError("Invalid event id")
    return {"eventId": event_id, "stage": stage_name(stage, run_id, **parts)}


def idempotency_key(consumer, event_id, run_id):
    ledger_key(event_id, c.CONSUMED, run_id, consumer=consumer)
    return f"{consumer}#{event_id}#{run_id}"


def put_stage(
    event_id, stage, run_id, now, days, *, detail_type, correlation_id=None, **fields
):
    parts = {}
    if stage == c.DUPLICATE:
        parts["epoch_ms"] = int(now.timestamp() * 1000)
    key = ledger_key(event_id, stage, run_id, **parts)
    ts = iso_timestamp(now)
    item = {
        **fields,
        **key,
        **ttl(now, days),
        "runId": run_id,
        "ts": ts,
        "detailType": detail_type,
    }
    if valid_id(correlation_id):
        item["correlationId"] = correlation_id
    item["status"] = {
        c.DUPLICATE: c.DROPPED_DUPLICATE,
        c.REPLAY: c.REQUESTED,
        c.RESUBMIT: c.RESUBMITTED,
    }.get(stage, stage)
    if stage == c.REJECTED:
        item.update(failureStatus=c.REJECTED, failureTimestamp=ts)
    body = item.get("rawPayload")
    if body is not None and len(body.encode("utf-8")) > c.MAX_EVENT_BYTES:
        del item["rawPayload"]
        item["rawPayloadOmitted"] = True
    args = {"Item": item}
    if stage == c.PUBLISHED:
        args.update(
            ConditionExpression="attribute_not_exists(#stage)",
            ExpressionAttributeNames={"#stage": "stage"},
        )
    return args


def _update(key, fields):
    return {
        "Key": key,
        "UpdateExpression": "SET " + ", ".join(f"#{k} = :{k}" for k in fields),
        "ExpressionAttributeNames": {f"#{k}": k for k in fields},
        "ExpressionAttributeValues": {f":{k}": v for k, v in fields.items()},
    }


def mark_failed(key, ts, receive_count, error, *, initialize=None, **fields):
    args = _update(
        key,
        dict(
            fields,
            ts=ts,
            status=c.FAILED,
            failureStatus=c.FAILED,
            failureTimestamp=ts,
            receiveCount=receive_count,
            lastError=error,
        ),
    )
    # A first failure may occur after earlier deliveries failed before writing.
    # On a condition miss the caller can try the other form without a GetItem.
    if initialize is None:
        initialize = receive_count == 1
    entry = {"ts": ts, "error": error}
    slot = (receive_count - 1) % 5
    path = "#attemptLog" if initialize else f"#attemptLog[{slot}]"
    args["UpdateExpression"] += f", {path} = :entry ADD #attempts :one"
    args["ExpressionAttributeNames"].update(
        {"#attemptLog": "attemptLog", "#attempts": "attempts"}
    )
    args["ExpressionAttributeValues"].update(
        {
            ":entry": [entry] if initialize else entry,
            ":one": 1,
            ":processed": c.PROCESSED,
        }
    )
    check = "attribute_not_exists" if initialize else "attribute_exists"
    args["ConditionExpression"] = (
        f"(attribute_not_exists(#status) OR #status <> :processed) AND {check}(#attemptLog)"
    )
    return args


def _remove_failure(args):
    args["UpdateExpression"] += " REMOVE #failureStatus, #failureTimestamp"
    args["ExpressionAttributeNames"].update(
        {"#failureStatus": "failureStatus", "#failureTimestamp": "failureTimestamp"}
    )
    return args


def clear_failure(key, ts, **fields):
    return _remove_failure(
        _update(key, dict(fields, status=c.PROCESSED, ts=ts, processedAt=ts))
    )


def resolve_original(key, resolved_by_run):
    args = _remove_failure(_update(key, {"resolvedByRun": resolved_by_run}))
    args["ConditionExpression"] = "attribute_exists(#failureStatus)"
    return args


def stage_query(event_id, stage):
    return {
        "KeyConditionExpression": "#id = :id AND begins_with(#stage, :prefix)",
        "ExpressionAttributeNames": {"#id": "eventId", "#stage": "stage"},
        "ExpressionAttributeValues": {":id": event_id, ":prefix": f"{stage}#"},
        "ConsistentRead": True,
    }
