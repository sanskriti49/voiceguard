UV ?= uv

.PHONY: run check benchmark
run:
	@$(UV) run --locked --no-dev voiceguard audit data/sample_calls.jsonl

check:
	$(UV) run --locked pytest -q
	$(UV) run --locked ruff check .
	$(UV) run --locked ruff format --check .
	$(UV) run --locked mypy src

benchmark:
	@$(UV) run --locked python scripts/benchmark.py
