# Build log

## Phase 0 — 2026-12-21

- Use Python 3.12 directly when available. This machine defaults to 3.14, so setup can also locate an existing 3.12 installation through uv offline.
- Generated constraints for Python 3.12 with uv's exclude-newer date of 2026-12-06. Installing requirements applies all 36 pins, including indirect dependencies.
- Keep analytics settings commented until enabled. Check both analytics patterns explicitly because the 28 supplied cases cover only the other seven files.
- Keep normal tests offline. The human-run patterns-live target points to the runner due in phase 1b. Verified the command with a dry run only.
- Setup, pip check and make test lint passed. No AWS calls or protected file changes.

## Phase 1a — 2026-12-21

- Defined classic ingress and domain buses and reused the supplied seven-day archive pattern. Rules and service access policies belong to phase 1b.
- Shared receive limits drive work queues and their DLQs. The analytics switch adds both queues and their alarm together. All queues accept 1 MiB and use SQS-managed encryption.
- Used one-minute maximums for seven alarms by default, eight with analytics. Queue outputs group URLs and ARNs by name.
- Omitted automatically projected table keys from ledger index field lists. DynamoDB uses expiresAt for expiry. The later consumer code sets the 15-day idempotency lifetime.
- With approval, initialized Terraform with the backend disabled and locked the AWS provider at 6.75.0. Git ignores the local .terraform directory.
- Terraform validation passed with six DynamoDB key deprecation warnings. Kept the existing index syntax for compatibility with the declared provider range. All 13 tests and lint checks passed. No AWS changes.
- Fix 35 defers AWS checks and cleanup to final deployment. Tracked the operator commands in [Pending AWS checks](PENDING_AWS.md).

## Phase 1b — 2026-12-21

- Derived original and replay rules from the work queues so analytics follows the existing switch. Intake matches the current account. Domain rules read the supplied files unchanged.
- Used the ingress retry limits for every target, with 10 retries and a one-hour event age limit. Restricted delivery permissions to the corresponding rule ARNs or the audit topic ARN.
- Reused the existing Makefile target. Tested the checker offline with simulated replies for all 28 cases and checked all nine pattern files structurally.
- Terraform validation passed with the six existing DynamoDB warnings. All 27 offline tests and lint passed. No AWS calls. Live matching remains in [Pending AWS checks](PENDING_AWS.md).

## Phase 1c — 2026-12-21

- Derived consumer permissions and environment settings from existing queues. Kept the dev host as the only role that can assume application roles. Demo instances use their own identities. Documented shared-host and ledger limits in PRODUCTION_READINESS.md.
- Required both SSH settings before opening port 22. Selected a 90-second heartbeat limit for workers. One-off tools have no heartbeat or automatic restart. Queue addresses expand inside the container after Compose loads the server environment.
- Added offline IAM and Compose checks using Docker Compose with the example environment. Two plan-only tests using Terraform 1.17.3 and a mocked provider checked the default and combined demo configurations. Run them with `terraform -chdir=infra test -filter=tests/compute.tftest.hcl` (plan-time mocks require Terraform 1.9+).
- All 33 tests and lint passed. Terraform validation reported the existing DynamoDB key warnings. Deferred live access, bootstrap, builds and deployment checks to PENDING_AWS.md.

## Phase 02 — 2026-12-21

- Compared minor versions numerically against the previous active or deprecated version within each major. Checked unsupported constructs even on first versions and new optional fields.
- Checked the whole manifest before registry access. Dry runs preview local intent without querying AWS. A repeat registration leaves the stored status alone. Deprecation requires a sunset date and retirement requires prior deprecation.
- Used Moto for registry and caller identity tests. All 66 offline tests and lint passed. Deferred live seeding to PENDING_AWS.md.

## Phase 03a — 2026-12-21

- Counted UTF-8 bytes across the entire queue body. Oversize takes priority over malformed JSON. Unsafe identifiers use the delivery ID and omit the correlation ID. An invalid run is recorded under `orig`.
- Checked all entry sizes before publishing. Entries from 250 KiB up to the exclusive 256 KiB limit travel alone. Retries preserve input order.
- Used fresh botocore configuration objects in the client factory and registry tool because botocore changes the supplied retry dictionary in place.
- Built DynamoDB Table arguments without reads. Failure history uses five list slots by receive count. DynamoDB needs a list before updating an index. If the first recorded failure occurs after delivery one, retry the conditional update with `initialize=True`. Both forms protect processed rows.
- All 141 offline tests and lint passed. No live calls.

## Phase 03b — 2026-12-21

- Added the intake validator and 37 offline tests covering all six rejection codes and fixes 1, 5, 9, 19, 21, 22, 24 and 25. The existing validator role already permits ledger queries.
- Checked every published run before replacing the current run's intake copy. Checked source after type recognition. Invalid runs use `orig`. If the prefixed EventBridge ID itself would exceed the key limit, use the SQS message ID.
- Sent quarantine messages before saving their IDs. A retry after a failed ledger write can send a second copy. Two validators can also publish concurrently. Consumers must handle repeated delivery safely.
- Cleared outstanding rejections after publication. A retry of the published run can finish interrupted cleanup without publishing again. It leaves later rejections open.
- Verified the learning example and ran `make test lint`. All 178 offline tests passed, along with Ruff and Terraform formatting. No live calls.

### Phase 03b review — 2026-12-21

- Wrote regression tests first for fixes 36–38. Nine cases failed before implementation, including an order whose amount became zero and was published.
- Kept Python integers and floats. Reject non-finite values and non-zero inputs that round to zero. Ignore exponent digits when deciding whether the original value was zero.
- Requested strongly consistent reads for both registry operations. Existing cache lifetimes are unchanged.
- Stored the SHA-256 checksum of the exact incoming UTF-8 body on the publication row. A later intake write can replace the stored body. Fix 38 requires Phase 6 ledger replay to warn and skip if it cannot verify that copy.
- All 194 offline tests and lint passed with `make test lint`.

### Unsafe number review on phase/03c — 2026-12-21

- Reproduced the lost IDs in 12 cases before changing the parser. It now flags unsafe numbers and finishes reading the envelope before rejecting it. Existing ID validation, fallbacks and size limits still apply.
- Verified that an unsafe amount before the metadata produced `REJECTED#first` under the real event ID. Publishing the corrected run cleared both failure fields and set `resolvedByRun` to `fixed`.
- All 198 offline tests and lint passed with `make test lint`.

### Envelope field review on phase/03c — 2026-12-21

- Six of eight new cases failed before the fix. Both normal parsing and early rejection now use the same `detail-type` value for the ledger, quarantine attribute and alert. Empty, non-string or over-256-character values become `unknown`.
- Applied the same rule to the source and EventBridge ID copied into intake rows. The metadata schema already limits producer, production time and version to shorter strings. Kept the original body, validated IDs and size checks unchanged.
- Verified oversized types with and without unsafe numbers, including bodies above the size cap. All 206 offline tests and lint passed with `make test lint`.

### Fix 39 on phase/03c — 2026-12-21

- Reproduced the 200 KiB cutoff before changing the worker. A rejected 205 KiB message lost its final `detail-type`. Quarantine now keeps the whole body through 240 KiB and uses the same byte limit as intake for larger messages.
- Tested a body containing 68,000 quotes and 34,000 Chinese characters at the limit and one byte above it. The larger serialized quarantine message measured 382,166 bytes including attributes, below 1 MiB.
- All 209 offline tests and lint passed with `make test lint`.

### Phase 03c — Producer simulator and fix 29 — 2026-12-21

- Added `python -m services.producer` with `send` and `bad`. Both use the shared publisher and only request the ingress bus. Each event gets fresh event and correlation IDs. Publication errors exit non-zero.
- Defaulted to version 1.0 and the example amount of 1,250 INR. Orders support 1.1 and 2.0 too. The optional failure flag goes in the event data.
- Kept the six proof 5 cases individually selectable. `all` includes a seventh case, `wrong-source`, which shares the bad envelope rejection code.
- Added 240 KiB of ASCII padding to an otherwise valid order. The offline publisher accepted a 246,173-byte entry. The validator rejected the 246,333-byte wrapped test message with `PAYLOAD_TOO_LARGE`. Tests enforce a strict upper bound of 256,000 bytes on both sizes.
- All 229 offline tests and lint passed with `make test lint`.

### Phase 04 — Consumers — 2026-12-22

- Added the shared SQS loop and four handlers. Each poll requests one message. Fraud uses the routing threshold of 1,000. Ledger results are capped at 1 KiB on a UTF-8 boundary.
- Fixes 6, 7 and 26 use the existing ledger helpers. One transaction creates a 15-day duplicate key and updates the processed row. Conditional failure writes protect completed work and preserve up to five attempts without ledger reads.
- For fixes 18 and 20, successful replays resolve this consumer's failure on replaySourceRun, defaulting to orig. The consumer leaves rejection, intake and publication rows alone (19, 21, 38). Source selection and digest comparison belong to phase 6. Consumer tests cover unsafe numbers (36). Existing validator tests cover registry consistency and quarantine boundaries (37, 39).
- All 250 tests and lint passed with `make test lint`. Moto simulated three receives and dead-letter delivery. No live AWS operations ran.
- Docker needed a temporary configuration directory because the home directory was read-only. Compose warned that Buildx was missing but built all six images with demo and tools enabled. The first build fetched Python and pip packages. A separate build with networking disabled for Dockerfile steps failed at pip install after DNS failures for boto3 (ResolutionImpossible, exit 1). A fresh build needs package access.

### Phase 05 — Trace and recovery — 2026-12-22

- Trace uses the replay profile for ledger queries. Correlation searches fetch each event once with a field list that excludes raw payloads. Failure searches read both open failure partitions. Missing or invalid production times leave latency unavailable.
- Fix 32 was already in the recovery policy. Redrive reads QueueArn from both queues. The runbook covers manual recovery and when to use each tool.
- Fixes 10 and 19 keep truncated messages in quarantine and leave resolution entirely to the validator. The resubmit command previews up to ten matches by default. Execution sends to intake, records RESUBMIT with the local username, then deletes from quarantine. The operations are separate, so a partial failure can cause another delivery. Reused the envelope number checks to prevent silent changes during JSON parsing.
- Offline tests exercise the repair through publication and trace. All 274 tests and lint passed with `make test lint`. Live checks remain in PENDING_AWS.md.

## Phase 06 — replay

Mode B limits unique candidates before fetching payloads, checks the selected publication against the exact stored body, and rechecks the source's selection fields. Only-failed looks at that consumer's source run. Publication precedes the request record, so interruption between them requires checking delivery. Mode A uses the normal rule ARN. Existing replay IAM already grants StartReplay on the domain bus. Routing checked structurally offline.

## Phase 07a — evidence

Run live from the host checkout so Compose can pause and restore workers, profiles can be selected and evidence persists. No Docker socket mount. Use an isolated deployment with an empty quarantine. Proof 5 restores message visibility and asks the operator to confirm emails. Proof 8 watches approximate queue counts for 60 seconds with unrelated workers stopped. The observation window cannot rule out indefinitely delayed delivery. Multi-instance IAM results require separate operator evidence. Only proof 7 and structural checks ran offline. Fake tests check the live logic.

## Phase 07b — operator documentation

Mapped the six objectives and twelve connections, documented recovery choices and limits, and separated workstation, dev host and demo host commands. Checked module and flag names, Compose services and mounts, role profiles, Terraform outputs, and six dry-run registrations offline. The proof runner needs a host Python environment and Compose access. Live instructions remain unverified.

## Phase 08 — audit fixes

Fixed all nine findings (FIXES 41 to 48). The routing patterns and pattern cases are protected files; the user approved the change. No AWS calls. The Compose test was not run in the fixing environment (no Docker).
