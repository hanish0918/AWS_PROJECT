"""Process one SQS delivery at a time. Handlers must be safe to repeat."""

import argparse
from datetime import UTC, datetime
from time import monotonic, sleep

from botocore.exceptions import BotoCoreError, ClientError

from shared import aws_clients, ledger
from shared import constants as c
from shared.config import load_config, require_env
from shared.logging_utils import log
from shared.shutdown import ShutdownController, heartbeat
from shared.unwrap_event import EnvelopeError, unwrap_event

AWS_ERRORS = (BotoCoreError, ClientError)


class SimulatedFailure(Exception):
    pass


class BaseConsumer:
    def __init__(self, name, queue_url, handler):
        self.name = name
        self.queue_url = queue_url
        self.handler = handler
        self.cfg = load_config("EVENT_LEDGER_TABLE", "IDEMPOTENCY_TABLE")
        db = aws_clients.session(self.cfg.region).resource(
            "dynamodb", config=aws_clients.client_config()
        )
        self.history = db.Table(self.cfg.resources["EVENT_LEDGER_TABLE"])
        self.keys = db.Table(self.cfg.resources["IDEMPOTENCY_TABLE"])
        self.sqs = aws_clients.client("sqs")

    def key(self, event):
        return ledger.ledger_key(
            event.event_id, c.CONSUMED, event.run_id, consumer=self.name
        )

    def fields(self, event, now):
        fields = dict(
            consumer=self.name,
            runId=event.run_id,
            detailType=event.detail_type,
            **ledger.ttl(now, self.cfg.ledger_ttl_days),
        )
        if event.correlation_id:
            fields["correlationId"] = event.correlation_id
        return fields

    def commit(self, event, key, count, start):
        if (
            self.cfg.allow_fault_injection
            and event.data.get("simulateFailConsumer") == self.name
        ):
            raise SimulatedFailure
        result = self.handler(event)
        now = datetime.now(UTC)
        ts = ledger.iso_timestamp(now)
        item = dict(
            key=key,
            consumer=self.name,
            eventId=event.event_id,
            runId=event.run_id,
            processedAt=ts,
            **ledger.ttl(now, c.IDEMPOTENCY_TTL_DAYS),
        )
        update = ledger.clear_failure(
            self.key(event),
            ts,
            **self.fields(event, now),
            receiveCount=count,
            result=result.encode()[:1024].decode(errors="ignore"),
            latencyMs=int((monotonic() - start) * 1000),
        )
        try:
            self.keys.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.keys.name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(#k)",
                            "ExpressionAttributeNames": {"#k": "key"},
                        }
                    },
                    {"Update": {"TableName": self.history.name, **update}},
                ]
            )
        except self.keys.meta.client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons")
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                return False
            raise
        return True

    def fail(self, event, count, error, receipt):
        now = datetime.now(UTC)
        key = self.key(event)
        try:
            try:
                row = self.history.update_item(
                    **ledger.mark_failed(
                        key,
                        ledger.iso_timestamp(now),
                        count,
                        error,
                        **self.fields(event, now),
                    )
                )["Attributes"]
                if len(row["attemptLog"]) > ledger.MAX_ATTEMPT_LOG:
                    self.history.update_item(
                        **ledger.trim_attempts(key, len(row["attemptLog"]))
                    )
            except self.history.meta.client.exceptions.ConditionalCheckFailedException:
                pass  # already PROCESSED, or another delivery trimmed first
        finally:
            self.sqs.change_message_visibility(
                **receipt, VisibilityTimeout=min(10 * count, 60)
            )

    def resolve(self, event):
        source = event.meta.get(c.REPLAY_SOURCE_RUN, c.ORIGINAL)
        try:
            key = ledger.ledger_key(
                event.event_id, c.CONSUMED, source, consumer=self.name
            )
            self.history.update_item(**ledger.resolve_original(key, event.run_id))
        except self.history.meta.client.exceptions.ConditionalCheckFailedException:
            pass
        except (*AWS_ERRORS, ValueError):
            log(
                self.name,
                "WARNING",
                "Could not resolve source failure",
                event_id=event.event_id,
                run_id=event.run_id,
            )

    def process(self, msg):
        start = monotonic()
        receipt = {"QueueUrl": self.queue_url, "ReceiptHandle": msg["ReceiptHandle"]}
        count = int(msg["Attributes"]["ApproximateReceiveCount"])
        duplicate = False
        error = None
        try:
            try:
                event = unwrap_event(msg, c.MAX_REPLAY_BYTES)
            except EnvelopeError as exc:
                event = exc
                error = exc.code
            else:
                key = ledger.idempotency_key(self.name, event.event_id, event.run_id)
                duplicate = "Item" in self.keys.get_item(
                    Key={"key": key}, ConsistentRead=True
                )
                if not duplicate:
                    try:
                        duplicate = not self.commit(event, key, count, start)
                    except Exception as exc:  # noqa: BLE001 - any handler or commit failure must retry
                        error = type(exc).__name__
            outcome = "duplicate skip" if duplicate else "Processed"
            log(
                self.name,
                "ERROR" if error else "INFO",
                "Retrying delivery" if error else outcome,
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                run_id=event.run_id,
                stage=c.CONSUMED,
                error_code=error,
                latency_ms=int((monotonic() - start) * 1000),
            )
            if error:
                self.fail(event, count, error, receipt)
                return
            # Also on duplicates: an earlier delivery may have stopped before this.
            if event.run_id != c.ORIGINAL:
                self.resolve(event)
            self.sqs.delete_message(**receipt)
        except AWS_ERRORS as exc:
            log(
                self.name,
                "ERROR",
                "Delivery left for retry",
                error_code=type(exc).__name__,
            )

    def run(self, stop, *, once=False, max_messages=None):
        handled = 0
        while not stop.requested and (max_messages is None or handled < max_messages):
            heartbeat()
            try:
                response = self.sqs.receive_message(
                    QueueUrl=self.queue_url,
                    WaitTimeSeconds=20,
                    MaxNumberOfMessages=1,
                    AttributeNames=["ApproximateReceiveCount"],
                )
            except AWS_ERRORS:
                log(self.name, "ERROR", "Queue poll failed")
                if once:
                    raise
                sleep(1)
                continue
            for msg in response.get("Messages", []):
                if stop.requested:
                    return
                self.process(msg)
                handled += 1
            if once:
                return


def main(handler):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-messages", type=int)
    args = parser.parse_args()
    name, url = require_env("CONSUMER_NAME", "CONSUMER_QUEUE_URL")
    BaseConsumer(name, url, handler).run(ShutdownController(), **vars(args))
