WORLDS ?= 20
SEED ?= 0

.PHONY: prove prove-rules prove-composer prove-npm

prove: prove-rules prove-composer prove-npm

prove-rules:
	uv run python -m tests.prove.rules --seed $(SEED)

prove-composer:
	uv run python -m tests.prove.composer --worlds $(WORLDS) --seed $(SEED)

prove-npm:
	uv run python -m tests.prove.npm --worlds $(WORLDS) --seed $(SEED)
