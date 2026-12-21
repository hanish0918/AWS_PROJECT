# IAM exceptions

| Role | Scope | Reason |
| --- | --- | --- |
| replay | `replay/*` in this account and region | replay names are chosen at runtime |
| replay | `events:ListReplays` on `*` | ListReplays has no resource scope |
| Each consumer | `<consumer>#*` on the idempotency table | consumer owns only its key prefix |
| dev-host | `AmazonSSMManagedInstanceCore` | managed Session Manager permissions for dev-host |
