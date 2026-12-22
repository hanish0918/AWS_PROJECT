# Trace and recovery

These commands are for the operator after deployment. Use the tools container with the profile shown. Replace EVENT with the event ID.

| Situation | Action | History needed |
| --- | --- | --- |
| A temporary outage sent a message to a dead-letter queue (DLQ) | Redrive unchanged to the same worker, keeping its run ID | DLQ message |
| The validator rejected an event | Preview a repair and resubmit to intake with a fresh run ID | Complete quarantine message |
| One consumer needs a whole time window | Phase 6 replay A from the archive, without per-event replay rows | Up to 7 days of archive, no ledger |
| One consumer needs selected events, correlations or failures | Phase 6 replay B with a record per event | Published events with matching ledger payloads, within LEDGER_TTL_DAYS |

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
