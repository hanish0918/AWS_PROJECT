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

## Round 2 (wins over PLANS.md and over earlier fixes above)
18. Replay source (replaces the --source-run default): use the newest run that has a PUBLISHED# row and read that run's INGESTED# payload. --source-run must also have a PUBLISHED# row. Remove meta.resubmitId before replaying and add meta.replaySourceRun.
19. Resolving rejections (replaces fix 10's resolve step): the resubmit tool never clears a failure. After ANY successful publish, the validator queries the event's REJECTED# rows and clears failureStatus/failureTimestamp on each, setting resolvedByRun.
20. Resolving consumer failures: the consumer does it, on CONSUMED#<name>#<replaySourceRun or orig>. The replay tool needs no UpdateItem.
21. INGESTED# is an unconditional Put (after the duplicate check), so it holds the latest payload for that run.
22. Source check: shared/constants.py maps order.created=acme.orders, payment.captured=acme.payments, inventory.reserved=acme.inventory. After the registry finds the type, a wrong or unmapped source is REJECT ENVELOPE_INVALID.
23. Replay role: StartReplay also needs the domain bus ARN.
24. Rejection order: send to quarantine, then write REJECTED# with quarantineMessageId. A retry may create a duplicate quarantine message; that is accepted.
25. An invalid run id is ENVELOPE_INVALID, recorded under run "orig".
26. Idempotency TTL is 15 days (longer than DLQ retention).
27. Known limit: two validators can both publish the same event. Consumer idempotency covers it. Document it, do not build locking.
28. Proof 5 uses six scenarios, one per rejection code: bad envelope, unknown type, unknown version, retired version, schema violation, oversize. Expect 6 REJECTED rows and 6 quarantine messages. Each consumer's rows equal the valid events that match ITS rule.
29. Producer CLI: `send --type order|payment|inventory [--version V] [--amount N] [--count N] [--fail-consumer NAME]` and `bad --scenario <one of the six|wrong-source|all>`. Print eventId and correlationId. Exit non-zero if publishing fails.
30. Phase 2 may create the parts of shared/ it needs (constants, config, aws_clients). Phase 3a completes them.
31. Lint is `ruff check .`, `ruff format --check .` and, once infra/ exists, `terraform fmt -check -recursive infra`.
32. Recovery role also gets GetQueueAttributes on intake and consumer queues; tools read QueueArn from it.
33. After enabling analytics, the human refreshes both /etc/eventmesh/env and /home/ec2-user/.aws/config from Terraform outputs.
34. make patterns-live runs under the human's admin identity. No project role gets TestEventPattern.
35. No AWS account until final deployment. Build and test offline only. Do not ask to run make patterns-live, terraform apply or live tests; list them in docs/PENDING_AWS.md.

## Validator review
36. In shared/unwrap_event.py, reject NaN, positive or negative Infinity, numbers that overflow to infinity, and non-zero numbers that round to zero as ENVELOPE_INVALID. Keep Python integers and floats. Do not switch to Decimal.
37. The validator uses ConsistentRead=True for both schema registry reads (GetItem for the version and Query for the event type).
38. Each PUBLISHED# row stores payloadSha256, the SHA-256 hex digest of the exact UTF-8 SQS body the validator read for that publication. In Phase 6, before modifying or publishing an event, Mode B replay must compare this digest with the SHA-256 of the same run's INGESTED# rawPayload, including when --source-run is supplied. Skip the event with a warning if either value is missing or the digests differ.
39. Quarantine keeps the complete originalBody with originalBodyTruncated=false through MAX_EVENT_BYTES (240 KiB of UTF-8). Only larger bodies are truncated to the longest complete UTF-8 prefix within that limit and marked originalBodyTruncated=true. This replaces the 200 KB cutoff in §8.
40. Replay names must not be 'orig' or start with 'rpl-' or 'rsb-' (any letter case). replay_cli rejects them before calling StartReplay. Implement and test in phase 6.

## Phase 08 audit
41. Reject unpaired surrogates and unserialisably deep JSON as ENVELOPE_INVALID.
42. The 240 KiB contract cap applies at intake. Consumers accept bodies up to 256 KiB (MAX_REPLAY_BYTES), because replay adds fields.
43. fraud and fraud_replay match amount only for schemaVersion 1.x and money.amount only for 2.x (approved change to protected files; 30 pattern cases). The fraud handler uses the same split. Still needs make patterns-live.
44. A confirmed duplicate also resolves the source failure, before the delete.
45. attemptLog is appended then trimmed to the newest 5 using UpdateItem ReturnValues (replaces the fixed slot in fix 6).
46. Proof 6 checks the assumed role before each matrix and probes PutEvents through shared/eb_client.
47. Proof 7 pins the complete list of IAM grants in infra/.
48. Registry expressions alias every attribute.
