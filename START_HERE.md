# Event mesh: your build plan

## The idea in 6 lines
Producers send events to a front door (ingress bus). A queue holds them. The validator checks each
against its contract (schema). Good ones go to the domain bus, whose rules deliver them to fraud,
billing and audit. Bad ones go to quarantine and you get an email. Every step is written to a ledger,
so you can trace and replay. Producers never know who consumes.

## 1. Set up Ubuntu (once)
    sudo apt update
    sudo apt install -y git make unzip curl gpg python3 python3-venv python3-pip bubblewrap docker.io docker-compose-v2
    sudo usermod -aG docker $USER      # then log out and in
    python3 --version                  # want 3.12; if older or newer, tell Codex before phase 0

Terraform (official HashiCorp repo):

    curl -fsSL https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp.gpg
    echo "deb [signed-by=/usr/share/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(. /etc/os-release && echo $VERSION_CODENAME) main" | sudo tee /etc/apt/sources.list.d/hashicorp.list
    sudo apt update && sudo apt install -y terraform

AWS CLI and Session Manager plugin (x86_64 laptop):

    curl -o /tmp/aws.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
    unzip -q /tmp/aws.zip -d /tmp && sudo /tmp/aws/install
    curl -o /tmp/ssm.deb https://s3.amazonaws.com/session-manager-downloads/plugin/latest/ubuntu_64bit/session-manager-plugin.deb
    sudo dpkg -i /tmp/ssm.deb

## 2. Make the project
    mkdir -p ~/event-mesh && cd ~/event-mesh
    unzip ~/Downloads/event-mesh-kit.zip
    cp ~/Downloads/PLANS.md .          # your original spec; adjust the path
    git init -b main && git add . && git commit -m "starter kit"

Only have the PDF of PLANS.md? Copy it to docs/PLANS.pdf and ask Codex once:
"Convert docs/PLANS.pdf to PLANS.md word for word, keeping all tables." Check section numbers, then commit.

Open the ~/event-mesh folder in the Codex app. Keep the default setting that asks before running
commands outside the project or using the network. Never give Codex your AWS keys.

First message: "Read AGENTS.md, FIXES.md and PLANS.md. List conflicts or gaps. Change nothing."

## 3. The loop, for every phase
    git switch main && git switch -c phase/<id>
1. New Codex thread. Paste the file from prompts/.
2. Read its plan, then say "go".
3. Run `make setup` (first time) and `make test lint` yourself.
4. New thread: paste prompts/review.md. Then tell the build thread which findings to fix.
5. Read docs/learning/<phase>.md, paste prompts/explain.md, answer the 3 questions.
6. Only when you can explain it:
       git switch main && git merge --no-ff phase/<id> && git tag done-<id>
Stuck? Paste the full error and say "Find the root cause first. Do not weaken tests."

## 4. Phases and checkpoints
| Prompt | You build | You can explain |
|---|---|---|
| 00_scaffold | project skeleton | repo layout, virtualenv, tests |
| 01a_core_infra | buses, queues, tables | Terraform, queue, dead-letter queue |
| 01b_routing | routing rules | content-based routing |
| 01c_compute | permissions, server, Docker | IAM least privilege, containers |
| 02_contracts | schema checks | backward compatibility |
| 03a_shared | common code | envelope, retries, logging |
| 03b_validator | the gatekeeper | contract failure vs temporary failure |
| 03c_producer | test event sender | loose coupling |
| 04_consumers | workers | idempotency (safe to receive twice) |
| GATE | all tests green | draw the whole flow from memory |
| 05_trace_recovery | trace and repair | correlation id, redrive, resubmit |
| 06_replay | replay | why replay targets one consumer |
| 07a_verify | 8 proofs | what each proof shows |
| 07b_docs | docs, diagram | limits of your design |
| 08_audit | final check | |

After the gate, follow docs/DEPLOYMENT_PLAYBOOK.md. Demo order: valid order, v2 order, bad event and
email, trace, stop fraud worker and restart it, replay to fraud only.
