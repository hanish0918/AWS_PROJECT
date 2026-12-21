# PLANS.md — Contract-Driven Enterprise Event Mesh & Content-Based Routing Layer

Authoritative technical specification. Precedence when instructions conflict:
**AGENTS.md rules > PLANS.md > the phase prompt > your own judgement.**
If something is ambiguous or two rules collide, STOP and ask. Do not guess, and do not silently deviate (record any approved deviation in `docs/BUILD_LOG.md`).

Sections are numbered (§) so phase prompts can cite them.

---

## §1 Scope, stack, naming

**Problem:** point-to-point integrations between autonomous teams cause cascading outages on schema changes. Build a decoupled event bus that validates events against versioned contracts, routes by content, quarantines malformed events safely, records every outcome, and supports replay.

**Six objectives → where they live**

| # | Objective | Primary location |
|---|---|---|
| 1 | Versioned contracts + compatibility rules | §3, `schemas/`, `tools/check_compat.py`, `tools/seed_registry.py` |
| 2 | Publish/consume through EventBridge | §2, §4, `services/producer`, `shared/eb_client.py` |
| 3 | Content-based routing rules | §5, `infra/patterns/*.json` |
| 4 | Validate + isolate malformed events | §8, `services/validator` |
| 5 | Record outcomes for trace + replay | §4.4 (ledger), §10 (trace/replay) |
| 6 | Prove loose coupling | §12, `tests/verify_loose_coupling.py` |

**Services:** EventBridge, SQS, SNS, DynamoDB, EC2, IAM (+ CloudWatch alarms as supporting service, + SSM Session Manager for access). No Lambda, no ECS, no S3 backend.
**Region:** `ap-south-1` (variable `aws_region`). **Python 3.12**, boto3, jsonschema (Draft 2020-12), click. **Terraform** >= 1.6, AWS provider `>= 5.60, < 7.0`, local state.

**Naming (prefix `em`, variable `name_prefix`)**

| Thing | Name |
|---|---|
| Buses | `em-ingress-bus`, `em-domain-bus`; archive `em-domain-archive` (7 days) |
| Queues | `em-intake-queue`/`-dlq`, `em-quarantine-queue`, `em-fraud-queue`/`-dlq`, `em-billing-queue`/`-dlq`, `em-audit-queue`/`-dlq`, `em-eb-delivery-dlq`; optional `em-analytics-queue`/`-dlq` |
| SNS | `em-ops-alerts` (quarantine alerts + alarms, email subscription), `em-domain-audit-topic` |
| Tables | `em-schema-registry`, `em-event-ledger`, `em-idempotency` |
| Rules | `em-ingress-catch-all`; on domain bus: `em-fraud`, `em-fraud-replay`, `em-billing`, `em-billing-replay`, `em-audit`, `em-audit-replay` (+ `em-analytics`, `em-analytics-replay`) |
| IAM roles | `em-<name>-role` for `producer, validator, fraud, billing, audit, replay, recovery, schema-admin, dev-host` (+ `analytics`) |
| AWS CLI profiles | `producer, validator, fraud, billing, audit, replay, recovery, schemaadmin, analytics` |

**Environment variables** are the only way code learns resource identifiers (see `.env.example`). Names:
`AWS_REGION, INGRESS_BUS_NAME, DOMAIN_BUS_NAME, DOMAIN_BUS_ARN, DOMAIN_ARCHIVE_ARN, INTAKE_QUEUE_URL, QUARANTINE_QUEUE_URL, {FRAUD,BILLING,AUDIT,ANALYTICS}_QUEUE_URL, {INTAKE,FRAUD,BILLING,AUDIT,ANALYTICS}_DLQ_URL, OPS_ALERT_TOPIC_ARN, {FRAUD,BILLING,AUDIT,ANALYTICS}_RULE_ARN, SCHEMA_REGISTRY_TABLE, EVENT_LEDGER_TABLE, IDEMPOTENCY_TABLE, LEDGER_TTL_DAYS (default 90, 0 disables), LOG_LEVEL, ALLOW_FAULT_INJECTION (default false)`; per consumer container: `CONSUMER_NAME`, `CONSUMER_QUEUE_URL`. `shared/config.py` reads them and fails fast with a clear message listing missing names.

---

## §2 Architecture

```mermaid
flowchart LR
  P[Producers] -->|PutEvents| IB[(ingress-bus)]
  IB -->|catch-all rule| IQ[[intake-queue]]
  IQ --> V[Validator]
  V <-->|read schemas| SR[(SchemaRegistry)]
  V -->|valid: PutEvents| DB[(domain-bus)]
  V -->|invalid| QQ[[quarantine-queue]]
  V -->|alert| OPS((ops-alerts SNS))
  V -->|INGESTED / VALIDATED / PUBLISHED / REJECTED| L[(EventLedger)]
  DB -->|em-fraud| FQ[[fraud-queue]] --> FW[Fraud worker]
  DB -->|em-billing| BQ[[billing-queue]] --> BW[Billing worker]
  DB -->|em-audit| AT((audit topic SNS)) --> AQ[[audit-queue]] --> AW[Audit worker]
  FW --> L
  BW --> L
  AW --> L
  FW --> I[(Idempotency)]
  BW --> I
  AW --> I
  RT[Replay tool] -->|reads| L
  RT -->|PutEvents targeted| DB
  RC[Recovery tools] -->|resubmit via SQS attribute| IQ
  RC -->|redrive| FQ
```

**Connection list (all must exist; the diagram in `docs/` must show every one)**
1. Producers → ingress-bus (PutEvents). 2. ingress-bus → intake-queue (catch-all rule). 3. Validator ← intake-queue. 4. Validator ↔ SchemaRegistry. 5. Validator → domain-bus (valid). 6. Validator → quarantine-queue + ops-alerts SNS (invalid). 7. **Validator → EventLedger** (INGESTED/VALIDATED/PUBLISHED/REJECTED/DUPLICATE). 8. domain-bus → consumer queues via content rules (Audit via SNS fan-out → SQS). 9. Consumers → EventLedger + Idempotency (one transaction). 10. Replay tool → EventLedger (read, REPLAY rows). 11. **Replay tool → domain-bus** (targeted republish) and Mode A via EventBridge archive replay. 12. Recovery tools: DLQ redrive, quarantine resubmit → intake-queue.

**Trust boundary:** only the Validator and the Replay tool may `PutEvents` to `domain-bus`. Producers may only `PutEvents` to `ingress-bus`.

---

## §3 Event contracts

### §3.1 Envelope
Every event is published to EventBridge as `Source`, `DetailType`, `Detail` (JSON string):
```json
{
  "source": "acme.orders",
  "detail-type": "order.created",
  "detail": {
    "meta": {
      "eventId": "6f1c2b0e-3a44-4c1e-9a55-0b9e3a1f7c10",
      "schemaVersion": "1.0",
      "correlationId": "c-20261221-0001",
      "causationId": null,
      "producedAt": "2026-12-21T10:00:00.123Z",
      "producer": "order-service"
    },
    "data": { "orderId": "o-1", "customerId": "c-1", "amount": 1250.0, "currency": "INR",
              "region": "APAC", "customerTier": "gold", "items": [{ "sku": "SKU-1", "quantity": 1 }] }
  }
}
```
* `eventType` ≡ `detail-type`. Sources: `acme.orders`, `acme.payments`, `acme.inventory`.
* `meta` is validated against `schemas/_envelope/meta.1.0.json` (repo file, not registry). It is **platform-owned and strict** (`additionalProperties: false`).
* **Leaf rule:** every `meta` field is a flat leaf (string/null). Never nest objects in `meta`, because EventBridge `exists` matching works only on leaf nodes.
* **Reserved fields** `replayTarget` and `replayId` are set only by the Replay tool and are never valid at ingress. `resubmitId` is set only by `tools/resubmit_quarantine.py` and is honoured only when the SQS message has attribute `recoveryOrigin = "resubmit_quarantine"` (see §8). Anything else → `ENVELOPE_INVALID`.
* `data` is validated against the registry schema for `(detail-type, meta.schemaVersion)`.
* **Wrapper:** SQS bodies delivered by EventBridge are the full event (`version, id, detail-type, source, account, time, region, resources, detail`). `detail` is already a JSON object there. All code reads through `shared/unwrap_event.py`.

### §3.2 Event types and versions
| detail-type | source | versions (status) |
|---|---|---|
| `order.created` | `acme.orders` | 0.9 (RETIRED), 1.0, 1.1 (adds optional `couponCode`), 2.0 (BREAKING: `amount`+`currency` replaced by nested `money{amount,currency}`) |
| `payment.captured` | `acme.payments` | 1.0 |
| `inventory.reserved` | `acme.inventory` | 1.0 |

Files already exist: `schemas/<type>/<MAJOR.MINOR>.json`, `schemas/manifest.json` (status + sunsetDate per version). **Do not rewrite them**; `check_compat` and tests must treat them as fixtures of record. Add new fixtures under `tests/fixtures/`.

### §3.3 Compatibility rules (`tools/check_compat.py`)
Version = `MAJOR.MINOR`. Within one MAJOR each new minor is compared to the previous minor (status ACTIVE or DEPRECATED). A new MAJOR starts a new baseline.

| Change | Verdict |
|---|---|
| Add optional property; add new event type; loosen a bound; add enum value | allowed (enum addition prints a WARNING: consumers must be tolerant readers) |
| Remove or rename a property | **breaking** |
| Change `type` of a property | **breaking** |
| Optional → required; add a new required property | **breaking** |
| Required → optional | **breaking** (consumers may rely on presence) |
| Tighten a bound: raise `minimum/minLength/minItems`, lower `maximum/maxLength/maxItems`, change `pattern`, `additionalProperties: true → false` | **breaking** |
| Remove an enum value | **breaking** |
| Any construct the checker does not understand (`oneOf/anyOf/allOf/$ref/if/then/not`, etc.) | **fail closed** |

Compare recursively through `properties` and array `items`. Exit codes: `0` compatible, `1` breaking, `2` usage error, `3` unsupported construct. Modes: no args = check every schema in `schemas/` per the manifest; `--old A --new B` = compare two files. Output lists each finding as `BREAKING|WARNING path: message`.

**Policies:** schemas are immutable once registered; consumers are tolerant readers (ignore unknown fields); at most the current and previous MAJOR are ACTIVE at once; deprecation lifecycle `ACTIVE → DEPRECATED (sunsetDate) → RETIRED`, never backwards.

### §3.4 Registry item (`em-schema-registry`)
PK `eventType` (S), SK `version` (S, `"1.1"`). Attributes: `major` (N), `minor` (N), `status` (S), `schema` (S, canonical JSON), `checksum` (S, SHA-256 of canonical JSON: `sort_keys=True, separators=(",", ":")`), `sunsetDate` (S, optional), `createdAt`, `createdBy` (caller ARN from STS). Sort versions numerically (`1.10 > 1.2`) in code, never lexicographically.

`tools/seed_registry.py`: reads `schemas/` + manifest; runs the compat check first (abort on failure); writes with `ConditionExpression="attribute_not_exists(eventType) AND attribute_not_exists(version)"`; on `ConditionalCheckFailed` it reads the item and compares checksums (same → "unchanged", different → error "immutable"); `--dry-run`; `--set-status {DEPRECATED|RETIRED} --event-type T --version V [--sunset-date D]` performs a conditional `UpdateItem` that only allows forward transitions and never touches `schema`/`checksum`.

---

## §4 AWS resources

### §4.1 Buses, archive, rules
* `em-ingress-bus` and `em-domain-bus`: custom buses.
* Archive `em-domain-archive` on the domain bus, 7-day retention, pattern `infra/patterns/archive.json` (archives only original, non-replay events).
* `em-ingress-catch-all` on the ingress bus: pattern `{"account": ["<current account id>"]}` built from `data.aws_caller_identity`. Target `em-intake-queue` with `dead_letter_config` → `em-eb-delivery-dlq` and `retry_policy` (max 10 attempts, max age 3600 s). **Never** an empty prefix; **never** an `acme.` prefix (non-matching events would be dropped silently — we want the validator to quarantine them).
* Domain-bus rules: see §5.

### §4.2 Queues and topics
| Queue | Visibility | Retention | DLQ / maxReceiveCount |
|---|---|---|---|
| intake | 60 s, long poll 20 s | 4 d | intake-dlq / **5** |
| quarantine | 60 s | 14 d | none |
| fraud, billing, audit (+analytics) | 60 s | 4 d | own DLQ / **3** |
| all DLQs, eb-delivery-dlq | 60 s | 14 d | – |

All queues: `sqs_managed_sse_enabled = true`. Every queue policy allows the sending service principal (`events.amazonaws.com` or `sns.amazonaws.com`) with a `Condition` on `aws:SourceArn` equal to the specific rule/topic ARN. `em-domain-audit-topic` has a topic policy allowing `events.amazonaws.com` with `aws:SourceArn` = the audit rules; its subscription to `em-audit-queue` sets `raw_message_delivery = true`. `em-ops-alerts` has an email subscription (`var.alert_email`, validated as non-empty).

### §4.3 CloudWatch alarms (`var.enable_alarms`, default true, ≤ 10 total)
`ApproximateNumberOfMessagesVisible > 0` on intake-dlq, each consumer DLQ, eb-delivery-dlq, quarantine-queue; `ApproximateAgeOfOldestMessage > 300` on intake-queue. Actions → `em-ops-alerts`. `treat_missing_data = notBreaching`.

### §4.4 DynamoDB (all PAY_PER_REQUEST, SSE on, point-in-time recovery on registry + ledger, `deletion_protection_enabled = var.deletion_protection` default false)

**Reserved words:** `status`, `ts`/`timestamp`, `name` are reserved. Always use `ExpressionAttributeNames` for every attribute in every expression.

**`em-event-ledger`** — PK `eventId` (S), SK `stage` (S). TTL attribute `expiresAt` (N, epoch s; set when `LEDGER_TTL_DAYS > 0`).
* GSI1 `correlation-index`: PK `correlationId`, SK `ts`. Projection INCLUDE `stage, runId, status, detailType, consumer, errorCode, attempts`.
* GSI2 `eventtype-index`: PK `eventType`, SK `ts`. **Sparse:** only `INGESTED#*` rows carry `eventType`. Projection INCLUDE `correlationId, schemaVersion, runId`.
* GSI3 `failure-index`: PK `failureStatus` (`REJECTED` | `FAILED`), SK `failureTimestamp`. **Sparse:** present only while a failure is unresolved. Projection INCLUDE `stage, runId, correlationId, errorCode, consumer, detailType`.

Run-qualified sort keys (`runId` ∈ `orig` | `<replayId>` | `<replay-name>` | `<resubmitId>`, always matching `[A-Za-z0-9._-]{1,64}`, never containing `#`):

| stage (SK) | written by | notes |
|---|---|---|
| `INGESTED#<run>` | Validator | conditional `attribute_not_exists`; holds `rawPayload` (the full SQS body string; if > 300 000 bytes store `rawPayloadOmitted=true` instead), `eventType`, `schemaVersion`, `producer`, `producedAt`, `receivedAt`, `ebId`, `source`, `sqsMessageId` |
| `VALIDATED#<run>` | Validator | `schemaChecksum`, `deprecated` (bool) |
| `PUBLISHED#<run>` | Validator | conditional `attribute_not_exists`; `domainEntryId`, `latencyMs` (publish − receive) |
| `REJECTED#<run>` | Validator | `errorCode`, `errorDetail` (≤ 10 strings), `quarantineMessageId`, `failureStatus="REJECTED"`, `failureTimestamp` |
| `DUPLICATE#<run>#<epochMs>` | Validator | `status="DROPPED_DUPLICATE"`; never in GSI3 |
| `CONSUMED#<consumer>#<run>` | Consumers | `status` PROCESSED\|FAILED, `attempts`, `receiveCount`, `lastError`, `attemptLog` (≤ 5 `{ts,error}`), `result` (≤ 1 KB string), `processedAt`, `latencyMs`; while failed: `failureStatus="FAILED"`, `failureTimestamp` |
| `REPLAY#<replayId>` | Replay tool | `mode`, `consumer`, `requestedBy`, `selection`, `batchId`, `status="REQUESTED"` |
| `RESUBMIT#<resubmitId>` | Recovery tool | `status="RESUBMITTED"`, `patchApplied`, `requestedBy`, `originalErrorCode` |

Every row also carries `runId`, `ts` (ISO-8601 UTC, ms, `Z`), `status`, `detailType`, `correlationId` (when known). When the id is unknown (unparseable body) the ledger key is `eb-<ebId>` or, failing that, `sqs-<MessageId>`.

**Failure resolution:** a successful `CONSUMED#…` for a run clears `failureStatus`/`failureTimestamp` on that same item (`REMOVE`) but keeps `attempts`, `lastError`, `attemptLog`. A successful *replay/resubmit* run never overwrites the original failed row; after its commit, the tool does a best-effort `UpdateItem` on the original row: `SET resolvedByRun = :run REMOVE failureStatus, failureTimestamp` (ignore `ConditionalCheckFailed`). History is never deleted.

**`em-idempotency`** — PK `key` (S) = `<consumer>#<eventId>#<runId>`. Attributes `consumer, eventId, runId, processedAt, expiresAt` (TTL, now + 7 d).

---

## §5 Routing (infra/patterns/*.json is the single source of truth)

| Rule | Pattern file | Target | Semantics |
|---|---|---|---|
| `em-fraud` | `fraud.json` | fraud queue | `order.created`, v1 `amount >= 1000` **or** v2 `money.amount >= 1000`, not a replay event |
| `em-fraud-replay` | `fraud_replay.json` | fraud queue | same content filter, `replayTarget = "fraud"` |
| `em-billing` | `billing.json` | billing queue | `payment.*` **or** (`order.created` with `schemaVersion` prefix `1.`), not a replay event |
| `em-billing-replay` | `billing_replay.json` | billing queue | same filter, `replayTarget = "billing"` |
| `em-audit` | `audit.json` | audit SNS topic | `source` prefix `acme.`, not a replay event |
| `em-audit-replay` | `audit_replay.json` | audit SNS topic | `replayTarget = "audit"` |
| `em-analytics(-replay)` | `analytics*.json` | analytics queue | only when `var.enable_analytics_consumer` |
| archive | `archive.json` | – | archive filter on the domain bus |

Terraform loads them with `file("${path.module}/patterns/x.json")`. Never inline or duplicate patterns.
Every SQS/SNS target sets `dead_letter_config` → `em-eb-delivery-dlq` and a `retry_policy`.

**Pattern rules:** `exists` only on leaf nodes (`detail.meta.replayTarget`); numerics use `{"numeric": [...]}`; prefix matching uses `{"prefix": "..."}`; OR logic uses `$or`.
**Contingency:** if `tools/test_patterns.py` shows EventBridge rejects or mis-evaluates a `$or` pattern, split that consumer's rule into two rules (e.g. `em-fraud-v1`, `em-fraud-v2`) targeting the same queue, update `tests/pattern_cases.json` accordingly, and log the decision. Never "fix" a pattern without running the live test.

`tests/pattern_cases.json` holds 28 positive/negative cases. `tools/test_patterns.py` (human-run, needs `events:TestEventPattern`, creates nothing) fills a full EventBridge event (`id, account, time, region, version, resources`) around each case's `source/detail-type/meta/data` (default meta: valid UUID `eventId`, `schemaVersion "1.0"`, etc.), calls `events.test_event_pattern`, compares with `expect`, prints a table, exits non-zero on any mismatch.

---

## §6 IAM (least privilege; zero wildcards except entries in `infra/IAM_EXCEPTIONS.md`)

Build with `aws_iam_policy_document`. Index ARNs listed explicitly. Every exception needs a `# iam-exception: <reason>` comment on or above the line and a row in `IAM_EXCEPTIONS.md`.

| Role | Allowed |
|---|---|
| producer | `events:PutEvents` on ingress-bus ARN |
| validator | intake queue: `ReceiveMessage, DeleteMessage, ChangeMessageVisibility, GetQueueAttributes, GetQueueUrl`; quarantine queue: `SendMessage`; ops-alerts: `sns:Publish`; registry: `GetItem, Query`; ledger: `GetItem, PutItem, UpdateItem`; domain-bus: `events:PutEvents` |
| fraud / billing / audit (/analytics) | own queue: `ReceiveMessage, DeleteMessage, ChangeMessageVisibility, GetQueueAttributes, GetQueueUrl`; idempotency: `GetItem, PutItem` with `ForAllValues:StringLike dynamodb:LeadingKeys = ["<consumer>#*"]`; ledger: `PutItem, UpdateItem` |
| replay | ledger table + its 3 index ARNs: `GetItem, Query`; ledger: `PutItem`; domain-bus: `events:PutEvents`; `events:StartReplay, DescribeReplay, ListReplays, CancelReplay` scoped to archive/replay ARNs where the service supports it |
| recovery | DLQs + quarantine: `ReceiveMessage, DeleteMessage, ChangeMessageVisibility, GetQueueAttributes`; DLQs: `StartMessageMoveTask, ListMessageMoveTasks, CancelMessageMoveTask`; intake + consumer queues: `SendMessage`; ledger: `GetItem, PutItem, UpdateItem` |
| schema-admin | registry: `GetItem, PutItem, UpdateItem, Query` |
| dev-host | `sts:AssumeRole` on the role ARNs above + AWS managed `AmazonSSMManagedInstanceCore` (documented exception) |

**Trust:** each role trusts the dev-host role. When `var.enable_multi_ec2_demo = true`, `producer` and `fraud` additionally trust `ec2.amazonaws.com` and get instance profiles for the two demo instances. Roles never trust each other. Consumers cannot `PutEvents` anywhere; producers have no SQS/DynamoDB access.
**Known residual risk (document in PRODUCTION_READINESS):** the ledger PK is `eventId`, so a consumer role can write any ledger row; only Idempotency is scoped by `LeadingKeys`. A producer is trusted not to forge `resubmitId` only because the validator requires the recovery message attribute (§8).

---

## §7 Shared libraries (`shared/`)

* `constants.py` — stage prefixes, error codes, status strings, reserved field names, regexes. One place; no magic strings elsewhere.
* `config.py` — typed env loading (§1), fail fast.
* `aws_clients.py` — boto3 session/client factory honouring `AWS_PROFILE`/`AWS_REGION`, botocore `Config(retries={"mode": "adaptive", "max_attempts": 5}, connect_timeout=5, read_timeout=25)`.
* `unwrap_event.py` — `unwrap_event(sqs_message) -> UnwrappedEvent` (dataclass: `raw, source, detail_type, eb_id, time, meta, data, event_id, correlation_id, run_id, body_size`). Raises `EnvelopeError(code="ENVELOPE_INVALID", reasons=[...])` for: body not JSON, not an object, missing `source/detail-type/detail`, `detail` not an object, missing/ non-object `meta` or `data`. **`run_id = meta.replayId or raw["replay-name"] or meta.resubmitId or "orig"`** (that precedence), validated against `[A-Za-z0-9._-]{1,64}`.
* `eb_client.py` — `put_events(client, entries) -> list[results]`: batches ≤ 10 entries and ≤ ~250 KB per request; raises `EntryTooLarge` locally for an entry ≥ 256 KB; inspects `FailedEntryCount`; retries **only the failed entries** with exponential backoff + full jitter (base 0.2 s, cap 5 s, max 5 attempts); raises `PutEventsError(failed_entries)` when exhausted. **Every** PutEvents in the repo goes through it.
* `ledger.py` — pure helpers for stage names, ISO timestamps, TTL, run-qualified keys, and DynamoDB expression builders (`mark_failed`, `clear_failure`, `put_stage`, `resolve_original`). Key-building logic exists only here.
* `logging_utils.py` — single-line JSON logs: `ts, level, service, eventId, correlationId, runId, stage, latencyMs` (+ `msg`, `errorCode`). **Never log `detail.data` or `rawPayload`** (PII).
* `shutdown.py` — `ShutdownController` trapping `SIGTERM`/`SIGINT`, exposing `.requested`; workers finish the in-flight message, then exit 0.
* Every worker loop touches `/tmp/healthy` each iteration (used by the container healthcheck).

---

## §8 Validator (`services/validator/worker.py`)

Long-poll intake (`WaitTimeSeconds=20`, `MaxNumberOfMessages=10`, request `ApproximateReceiveCount` and all message attributes). Schema cache TTL 60 s (negative results cached 5 s). Per message:

1. `unwrap_event`. `EnvelopeError` → **REJECT** `ENVELOPE_INVALID`.
2. Reserved fields: `meta.replayTarget` or `meta.replayId` present → REJECT `ENVELOPE_INVALID` ("reserved field"). `meta.resubmitId` present but SQS attribute `recoveryOrigin != "resubmit_quarantine"` → REJECT `ENVELOPE_INVALID`.
3. Validate `meta` against `schemas/_envelope/meta.1.0.json` → REJECT `ENVELOPE_INVALID`.
4. Duplicate check: `GetItem(ConsistentRead)` on `PUBLISHED#<run>`. Exists → outcome **DUPLICATE**: write `DUPLICATE#<run>#<epochMs>`, log, delete from intake. **No quarantine, no SNS alert** (duplicates are expected under at-least-once delivery).
5. Write `INGESTED#<run>` (conditional; ignore `ConditionalCheckFailed`).
6. Registry lookup: no item for `eventType` → REJECT `UNKNOWN_TYPE`; type exists but version missing → REJECT `UNKNOWN_VERSION`; status `RETIRED` → REJECT `VERSION_RETIRED`; `DEPRECATED` → accept, set `deprecated=true`, log WARNING.
7. `jsonschema` Draft 2020-12 validation of `data` (no format assertions). Errors sorted by path, first 10 → REJECT `SCHEMA_VIOLATION`.
8. Valid: write `VALIDATED#<run>`; republish to `domain-bus` via `eb_client` with `Source=raw["source"]`, `DetailType=raw["detail-type"]`, `Detail=json.dumps(raw["detail"])` — **never** wrap the wrapper again; conditional-put `PUBLISHED#<run>` (ignore `ConditionalCheckFailed`); delete from intake. (At-least-once: a crash between publish and the ledger write re-publishes; consumers are idempotent.)

**REJECT procedure (contract failure):** write `REJECTED#<run>` (with `failureStatus`/`failureTimestamp`) → send to quarantine queue (JSON body `{errorCode, errorDetail, ledgerEventId, runId, sqsMessageId, rejectedAt, originalBody, originalBodyTruncated}`; `originalBody` truncated to 200 KB; message attributes `errorCode`, `detailType`) → publish SNS alert (subject `[event-mesh] Quarantined <errorCode> <detailType>`; body has ids and codes only, no payload; **best-effort**: failure is logged at ERROR and does not block) → delete from intake.

**Transient failures** (botocore `ClientError` throttling/5xx, `EndpointConnectionError`, timeouts, `PutEventsError`, DynamoDB outage): never quarantine, never delete. Log ERROR, `ChangeMessageVisibility` to `min(5 * 2**(receiveCount-1), 60)` seconds, continue. After 5 receives SQS moves it to `intake-dlq`. A message is a contract failure only when one of steps 1–3, 6, 7 says so.

Rejection codes (5): `ENVELOPE_INVALID, UNKNOWN_TYPE, UNKNOWN_VERSION, VERSION_RETIRED, SCHEMA_VIOLATION`. There is deliberately no payload-size code: EventBridge already rejects entries > 256 KB at `PutEvents`.

---

## §9 Consumers (`services/consumers/`)

`base_worker.py` (class `BaseConsumer(name, queue_url, handler)`; CLI flags `--once`, `--max-messages` for tests). Per message:
1. `unwrap_event`; on `EnvelopeError` record a FAILED row (fallback ledger id) and leave the message for retry/DLQ.
2. `key = f"{name}#{event_id}#{run_id}"`. **Pre-check** `GetItem(ConsistentRead)` on Idempotency; exists → log "duplicate skip", delete message, continue.
3. If `ALLOW_FAULT_INJECTION == "true"` and `data.simulateFailConsumer == name` → raise `SimulatedFailure`.
4. Run the handler (pure domain logic; returns a short result string).
5. **Commit** with one `TransactWriteItems`: `Put` Idempotency (`attribute_not_exists(#k)`, `expiresAt = now + 7d`) + `Put` `CONSUMED#<name>#<run>` (`status=PROCESSED`, and — if a failure row existed for this run — the same Put replaces it, thereby dropping `failureStatus`/`failureTimestamp` while carrying forward `attempts`, `lastError`, `attemptLog` read in step 2's second `GetItem`; simpler equivalent allowed: `Update` with `REMOVE`).
6. `TransactionCanceledException` whose reason is `ConditionalCheckFailed` on the Idempotency item → duplicate: delete message, log, no error.
7. After a successful commit, `delete_message`. For `run_id != "orig"`, then best-effort `resolve_original` (§4.4).
8. **Any other exception** during 3–5: update `CONSUMED#<name>#<run>` (`status=FAILED`, `attempts = if_not_exists(attempts,0)+1`, `lastError`, `attemptLog` append (cap 5), `failureStatus="FAILED"`, `failureTimestamp`, `receiveCount`), do **not** delete, `ChangeMessageVisibility` to `min(10 * receiveCount, 60)`. After 3 receives SQS moves it to the DLQ.

Handlers (thin, deterministic, no external side effects): `fraud_worker` (returns `"REVIEW"`/`"CLEAR"` by amount, reading `amount` or `money.amount`), `billing_worker` (returns `"INVOICE:<orderId>"`, tolerates unknown fields, handles `payment.*` and v1 `order.created`), `audit_worker` (returns `"AUDITED"`), `analytics_worker` (returns `"COUNTED"`). Each is launched with its own `AWS_PROFILE`, `CONSUMER_NAME`, `CONSUMER_QUEUE_URL`.
**Delivery semantics:** at-least-once; handlers must be safe to repeat (they are), because a crash between handler and commit re-runs the handler.

---

## §10 Trace, replay, recovery tools (`tools/`)

* **`trace_cli.py`** — `--correlation-id`, `--event-id`, `--failures [--since ISO]` (queries GSI3 partitions `REJECTED` and `FAILED`), `--json`. For correlation queries use GSI1 then fetch each event's rows (exclude `rawPayload` via `ProjectionExpression`). Group by `runId` (`orig`, replay ids, resubmit ids); inside a group sort by `ts`; print stage, status, delta-ms from the previous stage, errors, `resolvedByRun`; end-to-end latency = last stage `ts` − `producedAt`.
* **`replay_cli.py`** — **Mode B (ledger-driven, surgical):** `b --consumer C` plus selection `--event-id` | `--correlation-id` | `--event-type T --from ISO --to ISO [--only-failed]`; reads `rawPayload` from `INGESTED#orig` (`--source-run` to override), takes `detail`, adds leaf `meta.replayTarget=C` and fresh `meta.replayId` (`rpl-<utc>-<6 hex>`), keeps `eventId`, publishes to `domain-bus` via `eb_client` using `Source`/`DetailType` from the stored wrapper, writes `REPLAY#<replayId>` row per event, prints the plan first; `--dry-run`, `--yes`, refuse > 100 events unless `--max-events N`. Events whose `rawPayloadOmitted` or expired ledger rows are skipped with a warning. **Mode A (archive replay):** `a --consumer C --from ISO --to ISO [--name N]` calls `events.start_replay` (`ReplayName` `[.A-Za-z0-9_-]{1,64}`, `EventSourceArn=DOMAIN_ARCHIVE_ARN`, `Destination={Arn: DOMAIN_BUS_ARN, FilterArns: [<consumer normal rule ARN>]}`); `a-status NAME` calls `describe_replay`. Replayed events carry top-level `replay-name`, which becomes the `runId`.
* **`redrive_dlq.py`** — `--queue {intake|fraud|billing|audit|analytics}`; `start_message_move_task(SourceArn=<dlq arn>, DestinationArn=<source queue arn>)`; `--status`, `--cancel`; documented manual receive/send fallback when `StartMessageMoveTask` is unavailable. Quarantine is **not** redrivable (use resubmit).
* **`resubmit_quarantine.py`** — default dry-run, `--execute` to act; selection `--event-id` / `--error-code` / `--max N`; optional `--patch patch.json` applied as JSON Merge Patch (RFC 7386) to `detail.data` only; generates `resubmitId` (`rsb-<utc>-<6 hex>`), sets `meta.resubmitId`, and **sends the (patched) wrapper to `intake-queue` with SQS message attribute `recoveryOrigin=resubmit_quarantine`**; on success deletes the quarantine message and writes `RESUBMIT#<resubmitId>` + resolves the original `REJECTED#orig` row (§4.4).
* **Decision matrix (also in RUNBOOK):** Mode A = re-deliver everything in a time window to one consumer, no ledger needed, limited to archive retention (7 d), no per-event ledger rows. Mode B = specific events/correlations/failures, ledger rows, limited by `LEDGER_TTL_DAYS`. DLQ redrive = same message, same run (`orig`), transient failures. Resubmit = event rejected by the validator.

---

## §11 Compute and deployment

* Single dev instance `t3.micro`, Amazon Linux 2023 (AMI from the public SSM parameter), default VPC (variable-driven), **no inbound rules** (access via SSM Session Manager; optional `var.ssh_cidr`/`var.key_name`, empty by default), 20 GiB gp3 encrypted, launch template with `metadata_options { http_tokens = "required", http_put_response_hop_limit = 2, http_endpoint = "enabled" }`, instance profile = dev-host role, `user_data` installs docker + compose plugin + git, creates a 2 GiB swap file, renders `/home/ec2-user/.aws/config` (profiles → role ARNs, `credential_source = Ec2InstanceMetadata`, `role_session_name`, region) and `/etc/eventmesh/env` (all env vars) from Terraform templates.
* `var.enable_multi_ec2_demo` (default false): two extra `t3.micro` instances (Producer role / Fraud role as instance profile). `var.enable_analytics_consumer` (default false): the whole fourth consumer (queue, DLQ, rules, SNS-free direct target, role, alarms) in `analytics.tf`, with zero edits elsewhere.
* Containers: python:3.12-slim, non-root uid 1000, `read_only: true` + tmpfs `/tmp`, mem_limit 128m, `restart: unless-stopped`, `stop_grace_period: 40s`, json-file log rotation (10m × 3), healthcheck on `/tmp/healthy` age, `~/.aws` mounted read-only, `env_file: /etc/eventmesh/env`, per-service `AWS_PROFILE`. Services: `validator`, `fraud-worker`, `billing-worker`, `audit-worker`; compose profiles `tools` (producer/tooling) and `demo` (`analytics-worker`). Install with `-c constraints.txt`.
* Terraform outputs: every bus/rule/queue/DLQ URL & ARN, topic ARNs, table names, role ARNs, instance ids, `aws_config` (rendered), `env_file` (rendered, sensitive=false).

---

## §12 Tests and the 8 decoupling proofs

**Offline (`pytest -q`, moto, no network):** contracts/compat (1.0→1.1 passes; synthetic 1.2 removing a field, retyping, tightening, adding required each fail; ACTIVE overwrite rejected; unsupported construct exits 3), envelope unwrap (wrapper parsing, run_id precedence, errors), `eb_client` (partial failure → only failed entries retried; exhaustion raises; oversize raises), validator (valid; every rejection code; reserved fields; resubmit attribute; duplicate dropped quietly; resubmit after quarantine; transient DynamoDB error leaves message undeleted and unquarantined; no double wrap; no ledger GSI3 attrs on healthy rows), consumers (idempotent redelivery; transaction atomicity; replay-name and replayId runs get distinct rows; failure → retry → DLQ semantics; fault injection off by default), trace/replay/recovery tools, static pattern checks (valid JSON, leaf `replayTarget`, no empty prefix, every case references an existing file), IAM lint, structure rules. Moto cannot evaluate EventBridge routing — that is what `make patterns-live` is for.

**Live (`pytest -m live` / `tests/verify_loose_coupling.py --live`)**

| # | Proof | Method | Pass criteria |
|---|---|---|---|
| 1 | Add a consumer with zero producer/other-consumer changes | `terraform apply -var enable_analytics_consumer=true`, start `analytics-worker`, send events | `CONSUMED#analytics#orig` rows appear; `git diff --stat` vs before shows nothing under `services/producer`, `services/validator`, other consumers |
| 2 | Consumer outage isolation | stop fraud-worker, send burst of high-value orders, check queue depth, restart | producers/validator unaffected; fraud queue depth grows; after restart all rows PROCESSED; zero loss |
| 3 | Additive v1.1 tolerant reader | send v1.1 with `couponCode` | billing PROCESSED without code changes |
| 4 | v1/v2 side by side | send v1.0 and v2.0 high-value orders | v1.0 → fraud+billing+audit; v2.0 → fraud+audit, **not** billing |
| 5 | Mixed valid + malformed isolation | interleaved burst incl. the 5 malformed scenarios | consumer rows == valid count exactly; 5 REJECTED rows; 5 quarantine messages; alert emails |
| 6 | IAM AccessDenied matrix | calls under each profile (single box) and under instance-profile identities (multi-EC2 demo) | producer: PutEvents(domain-bus) / ReceiveMessage(fraud) / GetItem(ledger) denied; validator: PutEvents(ingress), PutItem(registry) denied; fraud: ReceiveMessage(billing), Idempotency key `billing#*`, any PutEvents denied; replay: ReceiveMessage denied; recovery: PutEvents denied; schemaadmin: PutEvents denied; fraud instance: `sts:AssumeRole` on producer denied |
| 7 | Static decoupling | grep/AST scan | zero references to consumer queue/ARN names, `domain-bus`, `DOMAIN_BUS`, `services.consumers` under `services/producer`; validator/producer never import consumer modules; producer IAM = PutEvents on ingress only |
| 8 | Targeted replay isolation | Mode B replay of one high-value event with `--consumer fraud` | exactly one new row `CONSUMED#fraud#<replayId>`; no new rows for billing/audit; their queues receive nothing |

`tests/verify_loose_coupling.py` runs proofs 7 and structural checks offline by default; `--live` runs 1–8 (1 and the multi-EC2 half of 6 are operator-assisted and print the exact commands). Output is a PASS/FAIL table plus evidence (ids, counts, captured `AccessDenied` messages) written to `docs/evidence/<date>.md`.

---

## §13 Observability and deliberately deferred items

Implemented: JSON logs, healthchecks, 7 CloudWatch alarms, SSE-SQS, PITR, ledger TTL, SSM instead of SSH, IMDSv2.
Deferred (document design + cost in `docs/PRODUCTION_READINESS.md`, do not build): private subnets + VPC endpoints; customer-managed KMS keys with a key policy for `events.amazonaws.com`/`sns.amazonaws.com`; SNS-topic encryption; out-of-order state guards (e.g. payment before order); SQS visibility-timeout heartbeats for long handlers; ASG scaling and EventBridge `PutEvents` TPS quota planning; per-consumer ledger write scoping; remote Terraform state with locking; multi-account/cross-region.

---

## §14 Phase map (each phase = own branch, fresh Codex session)

`0 scaffold → 1a core infra → 1b routing + policies + pattern tester → 1c IAM + compute + compose → 2 contracts → 3a shared libs → 3b validator → 3c producer simulator → 4 consumers → 5 trace + recovery → 6 replay → 7a verification suite → 7b docs → 8 whole-repo audit`. Prompts are in `prompts/`. Offline gate before touching AWS: phases 0–4 green. Live deployment: `docs/DEPLOYMENT_PLAYBOOK.md`.
