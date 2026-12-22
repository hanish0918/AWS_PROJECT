# How an event travels

This diagram describes the configured architecture. AWS delivery remains unverified. Numbers match §2 of the plan.

```mermaid
flowchart LR
  P[Producer] -->|1 PutEvents| I[(Ingress bus)]
  I -->|2 account catch-all| Q[Intake queue]
  Q -->|3 poll| V[Validator]
  V <-->|4 schema lookup| S[(Schema registry)]
  V -->|5 valid| D[(Domain bus)]
  V -->|6 invalid| X[Quarantine queue]
  V -->|6 alert| N((Ops SNS))
  N --> Email
  V -->|7 INGESTED VALIDATED PUBLISHED REJECTED DUPLICATE| L[(Event ledger)]
  D -->|8 high value| F[Fraud queue]
  D -->|8 payment or v1 order| B[Billing queue]
  D -->|8 audit| A((Audit SNS))
  A --> AQ[Audit queue]
  D -.->|8 optional| Y[Analytics queue]
  F --> FW[Fraud worker]
  B --> BW[Billing worker]
  AQ --> AW[Audit worker]
  Y --> YW[Analytics worker]
  FW & BW & AW & YW --> T[Per-worker transaction]
  T -->|9 outcome| L
  T -->|9 deduplication key| K[(Idempotency)]
  R[Replay tool] <-->|10 read and record REPLAY| L
  R -->|11 Mode B targeted event| D
  D --> H[(Seven-day archive)]
  R -->|11 Mode A StartReplay| H
  H -->|one normal rule| D
  X --> C[Recovery tools]
  C -->|12 resubmit with recoveryOrigin| Q
  C -->|12 start redrive| Z[Worker dead-letter queues]
  Z -->|original queue| Q & F & B & AQ & Y
```

Only validator and replay application roles publish to the domain bus. Normal rules require an absent replay target. Mode B supplies a target and must pass that consumer's replay rule. Mode A limits the archive destination to one normal rule. Audit receives raw EventBridge messages through SNS. Analytics uses its own queue when enabled.

Each worker records success and a duplicate guard together for the consumer, event ID and run. Failed attempts are recorded separately. The validator sends a rejected wrapper to quarantine before recording its message ID. A repaired wrapper must pass validation again.

Each work queue has its own dead-letter queue. Separately, EventBridge target delivery failures go to the shared delivery dead-letter queue. See the [runbook](RUNBOOK.md) before moving any message.
