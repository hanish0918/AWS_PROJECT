# Pending AWS checks

All items are deferred until final deployment under fix 35. Follow the [deployment playbook](DEPLOYMENT_PLAYBOOK.md) for setup and run these steps yourself. Replace `YOU@example.com` with your alert address.

## Local checkout

- [ ] Phase 1b deferred this check because there is no AWS account yet. From the repository root, run `make patterns-live` using your admin identity. Expect 30 PASS rows and exit code 0. The supplied cases exclude analytics.
- [ ] In `infra/` after `terraform init`, `terraform plan -var alert_email=YOU@example.com -out demo.tfplan` saves the proposed resource changes for review.
- [ ] After reviewing the plan, `terraform apply demo.tfplan` in the same directory deploys the saved changes. Check that it succeeds and confirm the SNS email subscription.

## Server checkout

- [ ] After the analytics baseline, refresh and host setup in playbook section 4, `.venv/bin/python tests/verify_loose_coupling.py --live` starts the eight proofs from the dev host with the environment loaded. Verify alerts for proof 5 and retain separate multi-host evidence for proof 6 and keep the evidence in `docs/evidence/`.

## Local cleanup

- [ ] From the repository root, `cd infra && terraform destroy -var alert_email=YOU@example.com` deletes the managed resources. Check that destruction completes before discarding local Terraform state.

## Phase 1c — final deployment only

- [ ] Review the default plan for one encrypted dev host, metadata tokens required, no inbound access and no analytics. For a custom VPC supply a matching subnet with outbound access.
- [ ] From the admin workstation in `infra/`, use `aws ssm start-session --target "$(terraform output -json instance_ids | jq -r '."dev-host"')"`. On the host run `sudo cloud-init status --wait`, `swapon --show`, `sudo -iu ec2-user`, `docker compose version` and `docker buildx version`. Verify 2 GiB swap, plugin downloads, profile ownership and mode 0644 on the env file.
- [ ] Follow the deployment playbook. Check image build, worker health, queue access, role identities and the proof 6 denial matrix. For the multi-EC2 demo verify producer and fraud directly with instance identities and no named profile. Those hosts lack dev-host SSM permissions. Arrange optional restricted SSH access for that demo.
- [ ] When enabling analytics, refresh **both** files on the running dev host. From `infra/` use `terraform output -raw env_file` and `terraform output -raw aws_config`. Transfer the respective contents to `/etc/eventmesh/env` (0644) and `/home/ec2-user/.aws/config` (owned by ec2-user). Run `docker compose --profile demo up -d --force-recreate` in the checkout. Verify the analytics worker is healthy and receives only matching events.

## Phase 02 — final deployment only

- [ ] Before starting workers, run `docker compose run --rm -e AWS_PROFILE=schema-admin tools python -m tools.seed_registry` from the server checkout. On a fresh table expect six registrations. Repeat the command and expect six unchanged entries.

## Phase 03b — final deployment only

- [ ] During proof 5, check the six rejection codes against six quarantine messages and six ledger rows. Match each stored quarantine message ID to its delivery. Verify the corrected event publishes and clears outstanding failures across runs.

## Phase 03c — final deployment only

- [ ] To repeat the oversize case after proof 5, run `docker compose run --rm -e AWS_PROFILE=producer tools python -m services.producer bad --scenario oversize`. Match the printed event ID to a `PAYLOAD_TOO_LARGE` rejection and quarantine message. Use the six individual scenarios for proof 5. The `all` option also sends `wrong-source`.

## Phase 05 — final deployment only

- [ ] Follow the [runbook](RUNBOOK.md) to check trace queries with the replay profile and queue ARN lookups, redrive and status with recovery. Check cancellation while a move is running.
- [ ] Preview a rejected order, verify it remains in quarantine, then execute its repair. Verify a RESUBMIT row and a new publication. Confirm the validator marks the original rejection resolved and it leaves the failure index.

## Phases 06 through 08 — final deployment only

- [ ] After proof 8 inspect the REPLAY row and fraud outcome for the requested run. Confirm the other queues and workers received no copy. Check Mode A with a recent archive window, its status and the selected worker's run.
- [ ] Save evidence and the manual checks for analytics, emails and instance roles. Investigate any FAIL or NOT RUN before claiming live verification.
- [ ] Review the audit findings with the instructor before deployment. Keep the workstation Terraform variables and state through cleanup.
