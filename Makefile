UV ?= uv

.PHONY: run check benchmark phase1
run:
	@$(UV) run --locked --no-dev voiceguard run

check:
	$(UV) run --locked pytest -q
	$(UV) run --locked ruff check .
	$(UV) run --locked ruff format --check .
	$(UV) run --locked mypy src

benchmark:
	@$(UV) run --locked voiceguard bench

phase1:
	@$(UV) run --locked --no-dev voiceguard audit data/sample_calls.jsonl
