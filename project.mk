WORLDS ?= 20
SEED ?= 0

.PHONY: prove prove-rules prove-composer

prove: prove-rules prove-composer

prove-rules:
	uv run python -m tests.prove.rules --seed $(SEED)

prove-composer:
	uv run python -m tests.prove.composer --worlds $(WORLDS) --seed $(SEED)
