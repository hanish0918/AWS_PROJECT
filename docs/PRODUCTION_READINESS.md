# Production readiness

**Offline tests only. AWS operation remains unverified.** Complete the [pending checks](PENDING_AWS.md) before relying on routing, delivery, IAM or recovery. This is a single-host demonstration.

## Operating limits

- A process on the shared development host can use instance metadata to assume other application roles. Profiles demonstrate role permissions. They do not isolate mutually untrusted workloads. The validator requires the recovery message attribute before accepting a resubmission ID.
- Consumer idempotency keys are scoped by name. The ledger is partitioned by event ID, so a consumer role can write another consumer's ledger row. Treat registry, ledger and archive access as sensitive. The publication checksum detects differing payloads but cannot protect against a writer replacing both records.
- Two validators can pass the duplicate check and both publish. The worker transaction suppresses repeat processing for the same consumer, event and run while its 15-day key exists. A fresh replay ID intentionally permits another outcome. Quarantine delivery and ledger recording are separate. A retry can create duplicate quarantine messages.
- The validator accepts a whole UTF-8 SQS body up to 240 KiB. Larger deliveries are rejected with a truncated quarantine copy. Near 1 MiB an EventBridge envelope can push the message beyond the SQS limit. The validator then never sees it. Inspect the EventBridge delivery dead-letter queue. The shared publisher also limits individual entries to below 256 KiB.
- Work queues retain four days, dead letters and quarantine 14 days, the archive seven days and the ledger normally 90 days. Ledger replay requires a published run and its matching body. Expiry or a missing record can make recovery impossible.
- JSON logs, worker health checks, SQS-managed encryption, registry and ledger point-in-time recovery, and seven default alarms provide basic monitoring and recovery. Analytics adds an eighth alarm. A heartbeat alone cannot prove delivery. Queue counts are approximate and negative delivery checks observe a bounded window.

## Deferred work and costs

| Need | Design and trade-off |
| --- | --- |
| Network isolation | Move hosts into private subnets with VPC endpoints and controlled outbound access. Budget for interface endpoint hours, data and any NAT traffic. |
| Key control | Use customer-managed KMS keys with least-privilege policies for EventBridge and SNS service principals where required. Budget for keys, API calls, rotation and policy maintenance. |
| SNS encryption | Enable encryption on audit and operations topics after testing publishers and subscriptions. Allow for KMS requests and extra permission checks. |
| Ordering | Guard state transitions with versions or conditional writes and hold early payments until orders arrive. Adds reads, storage and reconciliation. |
| Long handlers | Extend SQS visibility while work progresses, with a bounded timeout. Adds SQS calls and can delay retry after a crash. |
| Capacity | Size an Auto Scaling group from queue age and backlog, load-test PutEvents quotas and request increases as needed. More instances and traffic cost more. |
| Ledger isolation | Partition writes by consumer or use separate tables. Budget for migration, additional indexes and cross-consumer trace queries. |
| Terraform collaboration | Move local state to encrypted remote storage with locking, versioning and limited access. Adds storage, requests and recovery procedures. |
| Account and region separation | Split workloads into accounts and plan cross-region routing, replication and failover drills. Budget for duplicate infrastructure, transfer and reconciliation. |
