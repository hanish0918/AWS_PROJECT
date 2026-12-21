# Rules for Codex
Precedence: AGENTS.md > FIXES.md > PLANS.md > the phase prompt > your judgement. Unclear or conflicting: STOP and ask.

## Work
- One phase per thread, on branch phase/<id>. Read AGENTS.md, FIXES.md and the cited PLANS.md sections first.
- Show a short plan and wait for "go" before editing.
- Smallest code that meets the spec. No features, layers or dependencies beyond PLANS.md and FIXES.md.
- Never edit schemas/, infra/patterns/ or tests/pattern_cases.json without asking.
- Never run terraform apply/destroy or any command that changes AWS. Never read or write credentials. Print the command for the human.
- Every behaviour gets a test. Finish only when `make test lint` passes. Never skip, delete or weaken a test to pass.
- Record decisions in docs/BUILD_LOG.md. Commit at the end. Do not push or merge.

## Teach (the user is a beginner)
At the end of each phase write docs/learning/<phase>.md, under one page, plain English:
what we built, why it exists, one real example traced through the code (file:line),
every new term in one sentence, one "break it" experiment the user can run, and 3 questions without answers.
Then ask the 3 questions in chat and correct the user's answers.
