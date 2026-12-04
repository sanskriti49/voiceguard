UV ?= uv
DOCKER ?= docker

.PHONY: run check bench benchmark phase1 docker-run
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

docker-run:
	$(DOCKER) build -t voiceguard:local .
	$(DOCKER) run --rm --network none --read-only voiceguard:local
	MSYS2_ARG_CONV_EXCL='*' $(DOCKER) run --rm --network none --read-only --tmpfs /tmp:mode=1777 --entrypoint /app/.venv/bin/python voiceguard:local -m voiceguard.phase4_report --output /tmp/voiceguard

phase1:
	@$(UV) run --locked --no-dev voiceguard audit data/sample_calls.jsonl
