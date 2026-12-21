# Deploy (you run these, not Codex). Start only after phase 4 is green.

## 0. Once
- AWS account with MFA on root. Create a budget alert in Billing before anything else.
- Use an admin identity that is not root (IAM Identity Center recommended): `aws configure sso`, then `export AWS_PROFILE=<name>`.
- `aws sts get-caller-identity` must show your account.
- Push the repo to GitHub (check no .env or tfstate is committed).

## 1. Test routing (creates nothing)
    make patterns-live
All 28 cases must pass.

## 2. Create resources
    cd infra
    terraform init
    terraform plan -var alert_email=YOU@example.com -out tf.plan
    terraform apply tf.plan
Read the plan before applying. Click the confirmation link in the SNS email.

## 3. Get onto the server
    aws ssm start-session --target <instance id from terraform output>
    sudo cloud-init status --wait
    sudo -iu ec2-user
    git clone <your repo url> mesh && cd mesh
    docker compose version
If docker says permission denied, exit and log in again.

## 4. Start and seed
    docker compose build
    docker compose run --rm -e AWS_PROFILE=schema-admin tools python -m tools.seed_registry
    docker compose up -d
    docker compose ps
    docker compose run --rm -e AWS_PROFILE=producer tools python -m services.producer --help
Use the commands from --help to send events, then trace one with tools/trace_cli.py.
(Exact service and module names come from phase 1c and 3c; phase 7b corrects this file.)

## 5. Prove it
    docker compose run --rm tools python tests/verify_loose_coupling.py --live
Follow the printed commands for proofs 1 and 6. Keep docs/evidence/ for your submission.

## 6. Delete everything (do this after every session you do not need it running)
    cd infra && terraform destroy -var alert_email=YOU@example.com
Keep terraform.tfstate on your laptop until destroy succeeds. Without it Terraform cannot clean up.
