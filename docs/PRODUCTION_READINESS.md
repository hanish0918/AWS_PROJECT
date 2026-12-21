# Access limits

The shared development host can assume every application role. A process with access to host metadata could select another profile. The profiles demonstrate permission boundaries for each role, with no isolation between mutually untrusted containers.

Consumer keys on the idempotency table start with the consumer name. The ledger instead uses the event ID as its partition key, so a consumer can write another consumer's ledger row. The validator must require the recovery message attribute before trusting a resubmission ID supplied in an event.
