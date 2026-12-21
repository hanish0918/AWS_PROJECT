# Pending AWS checks

All items are deferred until final deployment under fix 35. Follow the [deployment playbook](DEPLOYMENT_PLAYBOOK.md) for setup and run these steps yourself. Replace `YOU@example.com` with your alert address.

## Local checkout

- [ ] Phase 1b deferred this check because there is no AWS account yet. From the repository root, run `make patterns-live` using your admin identity. Expect 28 PASS rows and exit code 0. The supplied cases exclude analytics.
- [ ] In `infra/` after `terraform init`, `terraform plan -var alert_email=YOU@example.com -out tf.plan` saves the proposed resource changes for review.
- [ ] After reviewing the plan, `terraform apply tf.plan` in the same directory deploys the saved changes. Check that it succeeds and confirm the SNS email subscription.

## Server checkout

- [ ] Once the registry is seeded and workers are running, `docker compose run --rm tools python tests/verify_loose_coupling.py --live` checks all eight decoupling proofs. Follow the prompts for proofs 1 and 6 and keep the evidence in `docs/evidence/`.

## Local cleanup

- [ ] From the repository root, `cd infra && terraform destroy -var alert_email=YOU@example.com` deletes the managed resources. Check that destruction completes before discarding local Terraform state.
