# Amendments to PLANS.md (these win)

## Size (AWS now allows 1 MB on EventBridge and SQS)
1. Contract cap: MAX_EVENT_BYTES = 240*1024, UTF-8 bytes of the whole SQS body. Larger: REJECT PAYLOAD_TOO_LARGE (6th code), checked right after unwrap (and also when unwrap fails). Never write an oversize rawPayload; store rawPayloadOmitted=true. SNS is still 256 KB, so this cap also protects audit fan-out.
2. Every SQS queue (including DLQs) sets max_message_size = 1048576. Otherwise large events fail before the validator sees them.
3. eb_client keeps a local 256 KB per-entry limit; EntryTooLarge is a permanent error, never "transient".
4. All event JSON: ensure_ascii=False, separators=(",", ":").

## Correctness
5. Validator duplicate check: Query (ConsistentRead) begins_with(stage,"PUBLISHED#") for the eventId; any row means duplicate, for any run. Add dynamodb:Query on the ledger to the validator role.
6. Consumers never GetItem the ledger. In TransactWriteItems use Update (SET ... REMOVE failureStatus, failureTimestamp). Keep the last 5 attemptLog entries without a ledger read (for example fixed slot by receiveCount).
7. A FAILED update has a condition: status is absent or not PROCESSED.
8. Replay (Mode B) only replays events that have a PUBLISHED# row. Rejected events must never reach consumers. --source-run does not bypass this.
9. Use eventId and correlationId as DynamoDB keys only if they are strings matching [A-Za-z0-9._-]{1,128}; else use the eb-<ebId> fallback id and omit correlationId. Bad ids must be quarantined, not retried into the DLQ.
10. Resubmit resolves the REJECTED#<runId named in the quarantine message>, not always #orig. Refuse to resubmit when originalBodyTruncated is true.
11. GSI projections: do not list key attributes (remove `stage` from correlation-index and failure-index INCLUDE lists).

## Deploy
12. user_data installs the Docker Compose and Buildx plugins itself (not in AL2023 default repos).
13. Compose mounts /home/ec2-user/.aws (full path, read-only). Containers run as uid 1000. chown ec2-user the .aws folder; /etc/eventmesh/env is mode 0644.
14. AWS provider 6: use real booleans true/false, never 0/1.
15. analytics: its env vars, IAM and compose entry are conditional from the start. After enabling, the human refreshes /etc/eventmesh/env on the running instance (terraform output env_file).
16. Profile and role name is schema-admin.
17. Use the classic custom event bus (aws_cloudwatch_event_bus, rules). Do NOT use the September 2026 enhanced bus or eventsv2.

## Known limit (document, do not build)
An event near 1 MB can exceed the queue limit after EventBridge adds its envelope, and is then lost to intake. Say so in PRODUCTION_READINESS.
