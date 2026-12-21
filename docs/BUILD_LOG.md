# Build log

## Phase 0 — 2026-12-21

- Use Python 3.12 directly when available. This machine defaults to 3.14, so setup can also locate an existing 3.12 installation through uv offline.
- Generated constraints for Python 3.12 with uv's exclude-newer date of 2026-12-06. Installing requirements applies all 36 pins, including indirect dependencies.
- Keep analytics settings commented until enabled. Check both analytics patterns explicitly because the 28 supplied cases cover only the other seven files.
- Keep normal tests offline. The human-run patterns-live target points to the runner due in phase 1b. Verified the command with a dry run only.
- Setup, pip check and make test lint passed. No AWS calls or protected file changes.
