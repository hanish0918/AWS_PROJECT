# Instructor-supervised AWS deployment

**Tested offline only.** These are human steps for a dedicated demo account. They create billable resources. Keep credentials, state, plans and account details private. Use separate workstation and server shells.

## 1. Workstation preparation

Enable root MFA and set a billing budget alert first. Use an administrative SSO identity for the lab. Install the [local prerequisites](../README.md), AWS CLI, Session Manager plugin and jq. Start at the repository root. Replace the profile name and email.

```sh
aws configure sso
export AWS_PROFILE=lab-admin AWS_DEFAULT_REGION=ap-south-1
export TF_VAR_alert_email=YOU@example.com
aws sso login
aws sts get-caller-identity
make setup
make test lint
make patterns-live
```

Check the account before running the live pattern tests. All 30 must pass. They use ap-south-1. Stop on any mismatch. Make the reviewed commit available to the host through a trusted checkout without copying workstation credentials.

## 2. Workstation infrastructure

```sh
cd infra
terraform init
terraform plan -out=demo.tfplan
terraform show demo.tfplan
```

Review the plan with your instructor. Expect one dev host, a reachable public subnet in the default VPC, outbound internet, no inbound rule and analytics off. A custom network needs a matching VPC and subnet. Keep the same variables for subsequent operations. Keep local state until cleanup succeeds.

```sh
terraform apply demo.tfplan
terraform output -json instance_ids
aws ssm start-session --target "$(terraform output -json instance_ids | jq -r '."dev-host"')"
```

Confirm the SNS subscription via email. Wait for the host to register with Session Manager if necessary.

## 3. Dev host

```sh
sudo cloud-init status --wait
swapon --show
sudo -iu ec2-user
```

In the new shell, set REPO_URL and REVISION to the accessible repository URL and reviewed commit. Check the 2 GiB swap, Docker group membership and file ownership. The host needs Python 3.12 and Make for the live runner.

```sh
git clone "$REPO_URL" mesh
cd mesh
git checkout --detach "$REVISION"
docker compose version
docker buildx version
stat -c '%U %a %n' /home/ec2-user/.aws /home/ec2-user/.aws/config /etc/eventmesh/env
sudo dnf install -y python3.12 python3.12-pip make
make setup
docker compose --profile tools build
docker compose run --rm -e AWS_PROFILE=schema-admin tools python -m tools.seed_registry
docker compose up -d
docker compose ps
```

Expect six registrations on a new table. Repeating the seed should report six unchanged. Wait for the validator and three workers to become healthy. Use the printed event ID in the second command.

```sh
docker compose run --rm -e AWS_PROFILE=producer tools python -m services.producer send --type order --amount 1250
docker compose run --rm -e AWS_PROFILE=replay tools python -m tools.trace_cli --event-id EVENT
```

Expect publication and processed fraud, billing and audit rows. Allow time for delivery. Use the [runbook](RUNBOOK.md) if rows are missing.

## 4. Proofs

Use a quiet deployment with empty quarantine before any malformed examples. On the dev host save the baseline before enabling analytics.

```sh
export BEFORE_ANALYTICS=$(git rev-parse HEAD)
```

On the workstation in infra/ set the flag for subsequent Terraform commands. Inspect the proposed changes before confirming.

```sh
export TF_VAR_enable_analytics_consumer=true
terraform apply
terraform output -raw env_file
terraform output -raw aws_config
```

On the running dev host replace the contents of /etc/eventmesh/env with the first output and /home/ec2-user/.aws/config with the second. Preserve ec2-user ownership of the profile directory and config. Verify the refreshed files and restart services.

```sh
sudoedit /etc/eventmesh/env
sudo chmod 0644 /etc/eventmesh/env
vi /home/ec2-user/.aws/config
set -a && . /etc/eventmesh/env && set +a
docker compose --profile demo up -d --force-recreate --build
docker compose --profile demo ps
git diff --stat "$BEFORE_ANALYTICS" -- services
```

Wait for all five services to be healthy and verify the diff is empty. Run from the host checkout in this shell. The runner pauses workers, sends events and requests confirmation of alert emails. It prints setup instructions again for reference.

```sh
.venv/bin/python tests/verify_loose_coupling.py --live
```

Check each result including NOT RUN. For the multi-instance part of proof 6 use the printed commands with instructor approval. The two additional hosts lack dev-host SSM access. Set the existing EC2 key name and restricted SSH source CIDR variables on the workstation first. Review changes to the shared security group. Prepare the same checkout and Python environment on each host. Verify instance identities without named profiles and retain the denial results separately. Keep all active Terraform variables set. Save the dated evidence outside the host before cleanup and redact account identifiers before sharing.

## 5. Workstation cleanup

Return to the original workstation shell in infra/ with the same state and variables. Review the destroy plan and confirm only the intended demo resources.

```sh
terraform plan -destroy
terraform destroy
terraform state list
```

Verify that no managed demo resources remain. Keep the state if cleanup fails and resolve the failure with your instructor.
