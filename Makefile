PYTHON ?= $(shell command -v python3.12 || uv --no-cache python find --system 3.12 --offline)
BIN := .venv/bin

.PHONY: setup test lint patterns-live

setup:
	$(PYTHON) -m venv .venv
	$(BIN)/python -m pip install -r requirements.txt

test:
	$(BIN)/python -m pytest -q -m "not live"

lint:
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	terraform fmt -check -recursive infra

patterns-live:
	$(BIN)/python -m tools.test_patterns
