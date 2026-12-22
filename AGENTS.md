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

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
