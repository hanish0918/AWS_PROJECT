# Contract-driven event mesh

A producer sends an order once. A validator checks the event against a versioned contract. EventBridge then routes it by content. A 1,250 INR order on version 1.0 reaches fraud, billing and audit. On version 2.0 the same amount lives under `money`, and only fraud and audit receive it by default. Invalid events go to quarantine for inspection and repair.

**Tested offline. AWS deployment and live routing remain unverified.** See [recorded evidence](docs/evidence/) and [pending checks](docs/PENDING_AWS.md).

## Run locally

Use Python 3.12, Make, Terraform 1.6+ and Docker with Compose v2. Setup downloads pinned packages. The checks use local fakes, static inspections and Compose configuration parsing. No AWS account is required.

```sh
make setup
make test lint
.venv/bin/python -m tools.check_compat
.venv/bin/python -m tools.seed_registry --dry-run
.venv/bin/python tests/verify_loose_coupling.py
```

The last command appends a dated report under `docs/evidence/`. Only proof 7 and structural checks run by default.

## Six objectives

| Goal | Where to look |
| --- | --- |
| Evolve contracts safely | [Schemas](schemas/), [compatibility checker](tools/check_compat.py), [registry](tools/seed_registry.py) |
| Publish and consume through EventBridge | [Producer](services/producer/), [publisher](shared/eb_client.py), [workers](services/consumers/) |
| Route by content | [Patterns](infra/patterns/), [rules and targets](infra/routing.tf) |
| Isolate malformed events | [Validator](services/validator/worker.py), [queues](infra/messaging.tf) |
| Trace outcomes and replay | [Ledger](shared/ledger.py), [trace](tools/trace_cli.py), [replay](tools/replay_cli.py) |
| Demonstrate independent operation | [Eight proofs](tests/verify_loose_coupling.py), [fake tests](tests/test_proofs.py) |

Read the [architecture](docs/ARCHITECTURE.md) first. Use the [operator runbook](docs/RUNBOOK.md) for incidents and the [production review](docs/PRODUCTION_READINESS.md) for limitations. The [deployment playbook](docs/DEPLOYMENT_PLAYBOOK.md) is for an instructor-supervised AWS session.
