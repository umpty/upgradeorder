WORLDS ?= 20
SEED ?= 0

.PHONY: bench prove prove-rules prove-composer prove-npm prove-python prove-workspace prove-placing

prove: prove-rules prove-composer prove-npm prove-python prove-workspace prove-placing

prove-rules:
	uv run python -m tests.prove.rules --seed $(SEED)

prove-composer:
	uv run python -m tests.prove.composer --worlds $(WORLDS) --seed $(SEED)

prove-npm:
	uv run python -m tests.prove.npm --worlds $(WORLDS) --seed $(SEED)

prove-python:
	uv run python -m tests.prove.python --worlds $(WORLDS) --seed $(SEED)

prove-workspace:
	uv run python -m tests.prove.workspace --worlds $(WORLDS) --seed $(SEED)

prove-placing:
	uv run python -m tests.prove.placing --worlds $(WORLDS) --seed $(SEED)

bench:
	uv run python -m tests.bench
