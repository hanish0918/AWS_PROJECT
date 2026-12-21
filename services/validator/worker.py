import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep

from botocore.exceptions import BotoCoreError, ClientError
from jsonschema import Draft202012Validator

from shared import aws_clients, eb_client, ledger
from shared import constants as c
from shared.config import load_config
from shared.logging_utils import log
from shared.shutdown import ShutdownController, heartbeat
from shared.unwrap_event import EnvelopeError, event_json, unwrap_event

META = Draft202012Validator(
    json.loads(
        (
            Path(__file__).resolve().parents[2] / "schemas/_envelope/meta.1.0.json"
        ).read_text()
    )
)
AWS_ERRORS = (BotoCoreError, ClientError)
QUARANTINE_BYTES = 200 * 1024


def errors(validator, value):
    issues = sorted(validator.iter_errors(value), key=lambda e: list(e.path))
    return [f"{e.json_path}: {e.message}"[:512] for e in issues[:10]]


def ignore_condition_miss(operation, **kwargs):
    try:
        operation(**kwargs)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


class Validator:
    def __init__(self, cfg, registry, ledger_table, sqs, sns, events):
        self.cfg = cfg
        self.registry = registry
        self.ledger = ledger_table
        self.sqs = sqs
        self.sns = sns
        self.events = events
        self.intake = cfg.resources["INTAKE_QUEUE_URL"]
        self.cache = {}

    def lookup(self, kind, version):
        now = monotonic()
        key = (kind, version)
        if key in self.cache and self.cache[key][0] > now:
            return self.cache[key][1]
        self.cache = {k: entry for k, entry in self.cache.items() if entry[0] > now}
        item = self.registry.get_item(
            Key={"eventType": kind, "version": version}, ConsistentRead=True
        ).get("Item")
        if item:
            result = (
                item["status"],
                item["checksum"],
                Draft202012Validator(json.loads(item["schema"])),
            )
        else:
            found = self.registry.query(
                ConsistentRead=True,
                KeyConditionExpression="#type = :type",
                ExpressionAttributeNames={"#type": "eventType"},
                ExpressionAttributeValues={":type": kind},
                Limit=1,
            )["Items"]
            result = (c.UNKNOWN_VERSION if found else c.UNKNOWN_TYPE, None, None)
        self.cache[key] = (now + (60 if item else 5), result)
        return result

    def record(self, event, stage, **fields):
        args = ledger.put_stage(
            event.event_id,
            stage,
            event.run_id,
            datetime.now(UTC),
            self.cfg.ledger_ttl_days,
            detail_type=event.detail_type,
            correlation_id=event.correlation_id,
            **fields,
        )
        if stage == c.PUBLISHED:
            ignore_condition_miss(self.ledger.put_item, **args)
        else:
            self.ledger.put_item(**args)

    def resolve(self, event_id, run_id, published_at=None):
        query = ledger.stage_query(event_id, c.REJECTED)
        while True:
            page = self.ledger.query(**query)
            for row in page["Items"]:
                if published_at and row.get("failureTimestamp", "") > published_at:
                    continue
                if "failureStatus" in row:
                    key = {"eventId": event_id, "stage": row["stage"]}
                    ignore_condition_miss(
                        self.ledger.update_item, **ledger.resolve_original(key, run_id)
                    )
            if "LastEvaluatedKey" not in page:
                return
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def reject(self, msg, event, code, reasons):
        body = msg["Body"].encode()
        ids = {
            "errorCode": code,
            "ledgerEventId": event.event_id,
            "runId": event.run_id,
            "sqsMessageId": msg["MessageId"],
        }
        payload = dict(
            ids,
            errorDetail=reasons,
            rejectedAt=ledger.iso_timestamp(datetime.now(UTC)),
            originalBody=body[:QUARANTINE_BYTES].decode(errors="ignore"),
            originalBodyTruncated=len(body) > QUARANTINE_BYTES,
        )
        sent = self.sqs.send_message(
            QueueUrl=self.cfg.resources["QUARANTINE_QUEUE_URL"],
            MessageBody=event_json(payload),
            MessageAttributes={
                k: {"DataType": "String", "StringValue": v}
                for k, v in {"errorCode": code, "detailType": event.detail_type}.items()
            },
        )
        omitted = {"rawPayloadOmitted": True} if len(body) > c.MAX_EVENT_BYTES else {}
        self.record(
            event,
            c.REJECTED,
            errorCode=code,
            errorDetail=reasons,
            quarantineMessageId=sent["MessageId"],
            **omitted,
        )
        try:
            self.sns.publish(
                TopicArn=self.cfg.resources["OPS_ALERT_TOPIC_ARN"],
                Subject=f"[event-mesh] Quarantined {code} {event.detail_type}"[:99],
                Message=event_json(ids),
            )
        except AWS_ERRORS:
            log(
                "validator",
                "ERROR",
                "Alert failed",
                event_id=event.event_id,
                error_code=code,
            )
        return c.REJECTED, code

    def validate(self, msg, event, start):
        meta = event.meta
        origin = (
            msg.get("MessageAttributes", {})
            .get(c.RECOVERY_ORIGIN, {})
            .get("StringValue")
        )
        if (
            c.REPLAY_TARGET in meta
            or c.REPLAY_ID in meta
            or (c.RESUBMIT_ID in meta and origin != c.RESUBMIT_ORIGIN)
        ):
            return self.reject(msg, event, c.ENVELOPE_INVALID, ["reserved field"])
        problems = errors(META, meta)
        if problems:
            return self.reject(msg, event, c.ENVELOPE_INVALID, problems)

        published = self.ledger.query(
            **ledger.stage_query(event.event_id, c.PUBLISHED), Limit=1
        )["Items"]
        if published:
            # A previous delivery may have stopped between publishing and resolution.
            if published[0]["runId"] == event.run_id:
                self.resolve(event.event_id, event.run_id, published[0]["ts"])
            self.record(event, c.DUPLICATE)
            return c.DUPLICATE, None

        kind = event.detail_type
        version = meta["schemaVersion"]
        self.record(
            event,
            c.INGESTED,
            rawPayload=msg["Body"],
            eventType=kind,
            schemaVersion=version,
            producer=meta["producer"],
            producedAt=meta["producedAt"],
            receivedAt=ledger.iso_timestamp(datetime.now(UTC)),
            ebId=event.eb_id,
            source=event.source,
            sqsMessageId=msg["MessageId"],
        )
        status, checksum, schema = self.lookup(kind, version)
        if status == c.UNKNOWN_TYPE:
            return self.reject(msg, event, status, ["Unknown event type"])
        if c.SOURCES.get(kind) != event.source:
            return self.reject(msg, event, c.ENVELOPE_INVALID, ["Invalid source"])
        if status == c.UNKNOWN_VERSION:
            return self.reject(msg, event, status, ["Unknown schema version"])
        if status == c.RETIRED:
            return self.reject(
                msg, event, c.VERSION_RETIRED, ["Retired schema version"]
            )
        problems = errors(schema, event.data)
        if problems:
            return self.reject(msg, event, c.SCHEMA_VIOLATION, problems)

        deprecated = status == c.DEPRECATED
        if deprecated:
            log(
                "validator",
                "WARNING",
                "Deprecated schema",
                event_id=event.event_id,
                run_id=event.run_id,
            )
        self.record(event, c.VALIDATED, schemaChecksum=checksum, deprecated=deprecated)
        entry = {
            "EventBusName": self.cfg.resources["DOMAIN_BUS_NAME"],
            "Source": event.source,
            "DetailType": kind,
            "Detail": event_json(event.raw["detail"]),
        }
        try:
            result = eb_client.put_events(self.events, [entry])[0]
        except eb_client.EntryTooLarge:
            return self.reject(msg, event, c.PAYLOAD_TOO_LARGE, ["Entry too large"])
        self.record(
            event,
            c.PUBLISHED,
            domainEntryId=result["EventId"],
            latencyMs=int((monotonic() - start) * 1000),
            payloadSha256=hashlib.sha256(msg["Body"].encode("utf-8")).hexdigest(),
        )
        self.resolve(event.event_id, event.run_id)
        return c.PUBLISHED, None

    def process(self, msg):
        start = monotonic()
        receipt = {"QueueUrl": self.intake, "ReceiptHandle": msg["ReceiptHandle"]}
        try:
            try:
                event = unwrap_event(msg)
            except EnvelopeError as exc:
                event = exc
                stage, code = self.reject(msg, event, exc.code, exc.reasons)
            else:
                stage, code = self.validate(msg, event, start)
            log(
                "validator",
                "INFO",
                "Handled message",
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                run_id=event.run_id,
                stage=stage,
                error_code=code,
                latency_ms=int((monotonic() - start) * 1000),
            )
            self.sqs.delete_message(**receipt)
        except (*AWS_ERRORS, eb_client.PutEventsError) as exc:
            log(
                "validator",
                "ERROR",
                "Retrying delivery",
                event_id=event.event_id,
                error_code=type(exc).__name__,
            )
            count = int(msg["Attributes"]["ApproximateReceiveCount"])
            try:
                self.sqs.change_message_visibility(
                    **receipt, VisibilityTimeout=min(5 * 2 ** (count - 1), 60)
                )
            except AWS_ERRORS:
                log(
                    "validator",
                    "ERROR",
                    "Visibility change failed",
                    event_id=event.event_id,
                )

    def run(self, stop):
        while not stop.requested:
            heartbeat()
            try:
                response = self.sqs.receive_message(
                    QueueUrl=self.intake,
                    WaitTimeSeconds=20,
                    MaxNumberOfMessages=10,
                    AttributeNames=["ApproximateReceiveCount"],
                    MessageAttributeNames=["All"],
                )
            except AWS_ERRORS:
                log("validator", "ERROR", "Intake poll failed")
                sleep(1)
                continue
            for msg in response.get("Messages", []):
                if stop.requested:
                    break
                self.process(msg)


def main():
    cfg = load_config(
        "INTAKE_QUEUE_URL",
        "QUARANTINE_QUEUE_URL",
        "OPS_ALERT_TOPIC_ARN",
        "DOMAIN_BUS_NAME",
        "SCHEMA_REGISTRY_TABLE",
        "EVENT_LEDGER_TABLE",
    )
    db = aws_clients.session(cfg.region).resource(
        "dynamodb", config=aws_clients.client_config()
    )
    Validator(
        cfg,
        db.Table(cfg.resources["SCHEMA_REGISTRY_TABLE"]),
        db.Table(cfg.resources["EVENT_LEDGER_TABLE"]),
        aws_clients.client("sqs"),
        aws_clients.client("sns"),
        aws_clients.client("events"),
    ).run(ShutdownController())


if __name__ == "__main__":
    main()
