# Trace and recovery

These commands are for the operator after deployment. Use the tools container with the profile shown. Replace EVENT with the event ID.

| Situation | Action | History needed |
| --- | --- | --- |
| A temporary outage sent a message to a dead-letter queue (DLQ) | Redrive unchanged to the same worker, keeping its run ID | DLQ message |
| The validator rejected an event | Preview a repair and resubmit to intake with a fresh run ID | Complete quarantine message |
| One consumer needs a whole time window | Replay A from the archive, without per-event replay rows | Up to 7 days of archive, no ledger |
| One consumer needs selected events, correlations or failures | Replay B with a record per event | Published events with matching ledger payloads, within LEDGER_TTL_DAYS |

## Inspect first

```sh
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.trace_cli --failures --since 2026-12-01T00:00:00Z
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.trace_cli --event-id EVENT --json
```

Use `--correlation-id ID` to group related events. Failures show open entries from the index. Event timelines include past failures and the run that resolved them. Times without a timezone use UTC.

## Redrive after fixing the outage

```sh
docker compose run --rm -e AWS_PROFILE=recovery tools python -m tools.redrive_dlq --queue fraud --status
docker compose run --rm -e AWS_PROFILE=recovery tools python -m tools.redrive_dlq --queue fraud
```

Check status again. Add `--cancel` to stop a running move. Messages already moved stay in the destination queue.

If StartMessageMoveTask is unavailable, first confirm no move is running. Using the recovery role, call SQS ReceiveMessage on the selected DLQ with MaxNumberOfMessages=1 and MessageAttributeNames=All. SendMessage to its matching work queue with the exact Body and MessageAttributes, including any recoveryOrigin. After a successful send returns a MessageId, call DeleteMessage on the DLQ with the receipt handle from that receive. If the send fails or its outcome is unclear, leave the source message in place and check the trace. Repeat one at a time. Never redrive quarantine.

## Repair a rejection

For an invalid amount, put `{"amount":10}` in repair.json in the current directory. Preview first.

```sh
docker compose run --rm -e AWS_PROFILE=recovery -v "$PWD/repair.json:/repair.json:ro" tools python -m tools.resubmit_quarantine --event-id EVENT --patch /repair.json --max 1
```

Add `--execute` only after checking the selection. A preview briefly hides received messages and restores visibility. SQS can return a different selection on a later poll. Use `--error-code CODE` to narrow the selection. The default maximum is ten matches. A patch affects only detail.data. Truncated bodies require a complete replacement from the producer.

Check the trace for PUBLISHED and resolvedByRun. The send, ledger write and quarantine deletion are separate operations. If interrupted, check the trace before retrying because intake may already have received a copy.

## Replay for one consumer

Mode B uses the latest unexpired publication. Replace EVENT or GROUP with a real ID and adapt the dates. Preview first.

```sh
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.replay_cli b --consumer fraud --event-id EVENT --dry-run
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.replay_cli b --consumer billing --correlation-id GROUP --only-failed --dry-run
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.replay_cli b --consumer audit --event-type order.created --from 2026-12-01 --to 2026-12-02 --dry-run
```

Remove `--dry-run` to confirm interactively. `--yes` accepts the printed plan automatically. More than 100 distinct candidate IDs requires an explicit `--max-events N`. Type windows include both endpoints and use ingestion time. `--source-run RUN` selects a specific published run. Missing, expired or mismatched payloads are skipped with a warning. `--only-failed` requires an open failure for that consumer and source run. Check the trace afterwards. A request can miss the consumer's content filter. Only successful processing can clear a failure. If a ledger write fails after publication, check delivery before retrying.

Mode A starts immediately. Choose a window inside the last seven days and a unique name of 1–64 letters, digits, dots, underscores or hyphens. Avoid orig and the prefixes rpl- and rsb- in any case.

```sh
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.replay_cli a --consumer fraud --from START_ISO --to END_ISO --name fraud-window
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.replay_cli a-status fraud-window
```

Only the selected normal rule receives archive events for evaluation. Check consumer rows too, since archive completion alone does not prove processing.

## Triage and verification

AWS procedures are pending live verification. Work from the dev host checkout after following the [playbook](DEPLOYMENT_PLAYBOOK.md). Use the demo profile when analytics is enabled.

```sh
docker compose ps
docker compose logs --tail 100 validator fraud-worker billing-worker audit-worker
docker compose --profile demo logs --tail 100 analytics-worker
```

- **Intake age over 300 seconds.** Check the validator heartbeat, registry access, queue URL and logs. Restore the worker before redriving intake. Work messages have a 60-second visibility timeout. Intake allows five receives and consumers three before dead lettering.
- **Missing event.** Trace the producer ID. If intake never appears, inspect the ingress target, delivery dead-letter queue and envelope size. An invalid envelope may have a fallback ledger ID. For a published event compare the source, version, amount and replay target with the [rules](../infra/patterns/). Check the audit SNS subscription too.
- **Consumer failure.** Fix the worker or its dependency. Inspect the original run and DLQ before choosing a single recovery method. A processed row for the intended consumer and run confirms success. Failure index updates can lag.
- **Delivery DLQ alarm.** Inspect the EventBridge target error and destination policy with the instructor. The worker redrive CLI does not handle this shared queue. Preserve the message until the correct destination and safe recovery path are established.
- **Quarantine alarm.** Match the SNS alert to a REJECTED row. For a missing order ID, use `{"orderId":"o-fixed"}` as the data patch. An incorrect source or schema version requires producer correction. Do not use a data patch to change metadata.

## Contract changes

From the workstation run `.venv/bin/python -m tools.check_compat` and `.venv/bin/python -m tools.seed_registry --dry-run` before deploying reviewed schema changes. A breaking change needs a new major version. Registered versions are immutable. After rebuilding the tools image use the seed command in the playbook. Review the consumer migration before changing a status. The following examples show separate lifecycle steps for a future migration. Replace the version and date. Retire only after the sunset and verification that producers have moved.

```sh
docker compose run --rm -e AWS_PROFILE=schema-admin tools python -m tools.seed_registry --set-status DEPRECATED --event-type order.created --version VERSION --sunset-date YYYY-MM-DD
docker compose run --rm -e AWS_PROFILE=schema-admin tools python -m tools.seed_registry --set-status RETIRED --event-type order.created --version VERSION
```

Deprecated events still publish with a warning. Retired versions go to quarantine. Status changes move forward only.
