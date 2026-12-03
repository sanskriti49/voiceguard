UV ?= uv

.PHONY: run check benchmark phase1
run:
	@$(UV) run --locked --no-dev python scripts/run_phase2.py

check:
	$(UV) run --locked pytest -q
	$(UV) run --locked ruff check .
	$(UV) run --locked ruff format --check .
	$(UV) run --locked mypy src

benchmark:
	@$(UV) run --locked python scripts/phase2_benchmark.py

phase1:
	@$(UV) run --locked --no-dev voiceguard audit data/sample_calls.jsonl
