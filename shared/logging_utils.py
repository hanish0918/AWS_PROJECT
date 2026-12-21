from datetime import UTC, datetime

from shared.ledger import iso_timestamp
from shared.unwrap_event import event_json


def log(
    service: str,
    level: str,
    msg: str,
    *,
    event_id=None,
    correlation_id=None,
    run_id=None,
    stage=None,
    latency_ms=None,
    error_code=None,
):
    """Only accept scalar log fields. Never serialize the event or its payload."""
    record = {
        "ts": iso_timestamp(datetime.now(UTC)),
        "level": level,
        "service": service,
        "eventId": event_id,
        "correlationId": correlation_id,
        "runId": run_id,
        "stage": stage,
        "latencyMs": latency_ms,
        "msg": msg,
        "errorCode": error_code,
    }
    if any(
        v is not None and not isinstance(v, (str, int, float)) for v in record.values()
    ):
        raise TypeError("Log fields must be scalar")
    print(event_json(record), flush=True)
