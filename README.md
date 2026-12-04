# VoiceGuard

VoiceGuard audits fintech voice conversations. It provides deterministic and contextual checks, incremental auditing, an authenticated FastAPI reviewer console, and a durable SQLite ledger. PostgreSQL, Redis, Kafka and an HTTP judge are optional.

## Run locally

From the repository root, use Python 3.12 and uv 0.13.12. These commands work in Git Bash, PowerShell and POSIX shells.

```sh
uv sync --locked
uv run --locked --offline voiceguard train --recipe final
uv run --locked --offline voiceguard serve --demo --model reports/latest/model.json --db reports/tier1-demo.sqlite3
```

Training reads the data checked into the repository and writes the frozen Tier 1 model to `reports/latest/model.json`. Git ignores the generated file, so a fresh checkout needs this step once. The command prints the model fingerprint. The first dependency sync may need internet access. Training and inference run offline.

Open `http://127.0.0.1:8763/` and choose **Use demo key**. The console header and startup log report the active tier. `--model` takes precedence over `VOICEGUARD_MODEL` and the YAML `model` setting. With no configured model, the service uses Tier 0 rules. Tier 1 adds contextual findings for reviewers and can route many benign calls to review.

The audit path is input validation and canonical ordering, deterministic policy checks, optional contextual scores, then a durable audit and review record. Authority comes from structured events supplied by a trusted exporter. For throughput assumptions, bounds and current evidence, see [SPEC.md](SPEC.md).

## Reproduce the evaluation

A single command installs the pinned environment if needed, trains Tier 1 and runs the sample evaluation end to end. Run it from the repository root.

```sh
uv run --locked python -m voiceguard.phase4_report --output reports/latest
```

Use `--offline` after the dependencies are cached. The final review measured 102 seconds in Git Bash on Windows, starting from a clean Git checkout with no project virtual environment or model and with cached dependency packages. The command is the same workflow as `make run`. It generates the model, evaluates the holdouts and measures three offline audit configurations. `make bench` adds repeated 90-second warm loads. `voiceguard run` exercises upload, review and WebSocket workflows.

```sh
uv run --locked --offline python scripts/review_load.py --model reports/latest/model.json --panel long
uv run --locked --offline python scripts/review_load.py --model reports/latest/model.json --panel development
uv run --locked --offline python scripts/review_load.py --model reports/latest/model.json --panel corrective-final
```

The [Problem 4 submission audit](SPEC.md#yubi-problem-4-submission-audit) records current verification and production limits. [Submission validation data](reports/submission_validation.json) contains the per-trial metrics and test results. The [historical metrics](reports/metrics.json) retain prior results with their source revisions. `voiceguard policy validate` prints the runtime policy fingerprint.

To reproduce model selection separately from final evaluation, run `uv run --locked python -m voiceguard.corrective --select reports/selection.json`. The candidate was frozen before the fresh holdout was written. Phase 4 commit `cf170c6` retains the original evaluation and cold-load measurements.

## Serve the console

```sh
uv run --locked voiceguard serve --demo
```

For an authenticated workspace, set `VOICEGUARD_API_KEY` or provide a YAML file with named principals and role assignments.

```sh
uv run --locked voiceguard serve --config service.yaml
```

```yaml
database: reports/service.sqlite3
model: reports/latest/model.json
workers: 2
reorder_window: 12
idle_seconds: 90.0
drift:
  baseline_seconds: 86400
  current_seconds: 3600
  min_samples: 30
```

An environment API key can be used with this file. YAML principals contain `name`, `key`, and `role` with roles `operator`, `reviewer`, and `viewer`. Demo mode binds only to loopback. An unset model runs Tier 0. Contextual findings are routed to review by default.

## CLI and API

```sh
uv run --locked voiceguard audit data/sample_calls.jsonl
uv run --locked voiceguard audit data/sample_calls.jsonl --db reports/audit.db --model reports/latest/model.json
uv run --locked voiceguard policy validate
uv run --locked voiceguard dlq retry data/sample_calls.jsonl --db reports/audit.db
uv run --locked voiceguard replay AUDIT_ID --db reports/audit.db
uv run --locked voiceguard report --db reports/audit.db
```

The first audit form preserves the Phase 1 deterministic interface. Durable replay and DLQ require the original configuration and, for a failed audit, the originally submitted file.

Send the API key as `X-API-Key` or a bearer token. Send a raw JSON, JSONL, or CSV body to `POST /ingest?format=jsonl`. Use `POST /ingest/turn` or `/ws/stream` for the same `start`, `event`, and `finish` envelopes. Browsers use the WebSocket subprotocols `voiceguard.v1` and `key.<API_KEY>`. See the protocol and durable receipt rules in [SPEC.md](SPEC.md).

When the audit engine or configuration changes, upload the original batch again or replay the stream from `start`. Old audits stay available in the ledger. Duplicate finishes under the same audit configuration return the original receipt.

## Optional services

Install pinned extras using `uv sync --locked --extra postgres --extra redis --extra kafka`. Set `VOICEGUARD_POSTGRES_DSN` or `VOICEGUARD_REDIS_URL` to enable the corresponding adapter. Kafka requires both `VOICEGUARD_KAFKA_BOOTSTRAP` and `VOICEGUARD_KAFKA_SPOOL`. Only immutable spool references, checksums and opaque partition fingerprints travel through Kafka. The spool is managed by the upstream operator. Redis stores expiring monitor summaries for replay verification.

The optional HTTPS judge requires `enable_judge: true` and `VOICEGUARD_JUDGE_ENDPOINT`, `VOICEGUARD_JUDGE_MODEL`, and `VOICEGUARD_JUDGE_KEY`. The endpoint receives typed, allowlisted vocabulary projections. The offline workspace requires none of these credentials.

## Container

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 \
  --entrypoint /bin/sh voiceguard -c 'voiceguard train --recipe final --output /tmp/model && voiceguard audit data/sample_calls.jsonl --db /tmp/audit.db --model /tmp/model/model.json'
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 voiceguard run --output /tmp/demo
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 \
  --entrypoint /app/.venv/bin/python voiceguard -m voiceguard.phase4_report --output /tmp/phase4
```

In Git Bash on Windows, prefix commands with `MSYS2_ARG_CONV_EXCL='*'` when they pass Linux paths to Docker. For a browser deployment, run `serve` with an explicit API key on a trusted network and a writable volume for the ledger. Read [the specification](SPEC.md), [dataset provenance](data/DATASETS.md), [historical Phase 3 results](reports/phase3_review.json), and [engineering defect log](AI_LOG.md).
