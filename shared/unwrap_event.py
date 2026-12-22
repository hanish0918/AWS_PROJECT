import json
import math
from dataclasses import dataclass

from shared import constants as c


def event_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class UnwrappedEvent:
    raw: dict
    source: str
    detail_type: str
    eb_id: str
    time: str | None
    meta: dict
    data: dict
    event_id: str
    correlation_id: str
    run_id: str
    body_size: int


class EnvelopeError(ValueError):
    def __init__(
        self,
        reason,
        event_id,
        run_id=c.ORIGINAL,
        correlation_id=None,
        code=c.ENVELOPE_INVALID,
        detail_type="unknown",
    ):
        super().__init__(reason)
        self.code = code
        self.detail_type = detail_type
        self.reasons = [reason]
        self.event_id = event_id
        self.run_id = run_id
        self.correlation_id = correlation_id


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(c.KEY_ID.fullmatch(value))


def _encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # an escaped, unpaired surrogate such as \ud800
        return False
    return True


def _envelope_text(value: object) -> str:
    if (
        isinstance(value, str)
        and 0 < len(value) <= c.MAX_ENVELOPE_FIELD_CHARS
        and _encodable(value)
    ):
        return value
    return "unknown"


def checked_float(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    # Only digits before the exponent determine whether the input was zero.
    if number == 0 and token.lower().partition("e")[0].strip("-0."):
        raise ValueError("Non-zero JSON number rounded to zero")
    return number


def unwrap_event(
    sqs_message: dict, max_bytes: int = c.MAX_EVENT_BYTES
) -> UnwrappedEvent:
    body = sqs_message.get("Body")
    fallback = f"sqs-{sqs_message.get('MessageId', 'unknown')}"
    if not isinstance(body, str):
        raise EnvelopeError("Missing SQS body", fallback)
    size = len(body.encode("utf-8"))

    # Defer rejection so IDs later in the envelope are available for the ledger.
    number_error = None

    def parse_float(token: str) -> float:
        nonlocal number_error
        try:
            return checked_float(token)
        except ValueError as exc:
            number_error = str(exc)
            return 0.0  # Rejected after extracting IDs.

    try:
        raw = json.loads(body, parse_constant=parse_float, parse_float=parse_float)
    except (ValueError, RecursionError):
        raw = None
    if not isinstance(raw, dict):
        raw = {}
    eb_id = raw.get("id")
    if valid_id(eb_id) and valid_id(f"eb-{eb_id}"):
        fallback = f"eb-{eb_id}"

    detail_type = _envelope_text(raw.get("detail-type"))
    detail = raw.get("detail")
    meta = detail.get("meta") if isinstance(detail, dict) else None
    data = detail.get("data") if isinstance(detail, dict) else None
    fields = meta if isinstance(meta, dict) else {}
    event_id = fields.get("eventId")
    correlation_id = fields.get("correlationId")
    safe_ids = valid_id(event_id) and valid_id(correlation_id)
    key = event_id if safe_ids else fallback
    run = fields.get(
        c.REPLAY_ID, raw.get("replay-name", fields.get(c.RESUBMIT_ID, c.ORIGINAL))
    )
    safe_run = isinstance(run, str) and c.RUN_ID.fullmatch(run)

    def error(reason, code=c.ENVELOPE_INVALID):
        return EnvelopeError(
            reason,
            key,
            run if safe_run else c.ORIGINAL,
            correlation_id if safe_ids else None,
            code,
            detail_type,
        )

    if size > max_bytes:
        raise error("SQS body exceeds the size limit", c.PAYLOAD_TOO_LARGE)
    if not safe_run:
        raise error("Invalid run id")
    if not raw:
        raise error("Expected a nonempty JSON object")
    for name in ("source", "detail-type"):
        if not isinstance(raw.get(name), str) or not raw[name]:
            raise error(f"Missing or invalid {name}")
    for name, value in (("detail", detail), ("meta", meta), ("data", data)):
        if not isinstance(value, dict):
            raise error(f"Expected object for {name}")
    if not safe_ids:
        raise error("Invalid eventId or correlationId")
    if number_error:
        raise error(number_error)
    try:
        usable = _encodable(event_json(raw))
    except RecursionError:
        usable = False
    if not usable:
        raise error("Invalid Unicode or nesting")
    return UnwrappedEvent(
        raw,
        _envelope_text(raw["source"]),
        detail_type,
        _envelope_text(eb_id),
        raw.get("time"),
        meta,
        data,
        event_id,
        correlation_id,
        run,
        size,
    )
