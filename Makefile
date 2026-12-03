UV ?= uv

.PHONY: run check bench benchmark phase1
run:
	@$(UV) run --locked --offline --no-dev python -m voiceguard.phase4_report --output reports/latest

check:
	$(UV) run --locked pytest -q
	$(UV) run --locked ruff check .
	$(UV) run --locked ruff format --check .
	$(UV) run --locked mypy src

bench:
	@$(UV) run --locked --offline python -m voiceguard.phase4_report --expanded --output reports/expanded

benchmark: bench

phase1:
	@$(UV) run --locked --no-dev voiceguard audit data/sample_calls.jsonl
