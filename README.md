# VoiceGuard

VoiceGuard audits fintech voice conversations. It provides deterministic and contextual checks, incremental auditing, an authenticated FastAPI reviewer console, and a durable SQLite ledger. PostgreSQL, Redis, Kafka and an HTTP judge are optional.

## Run offline

Use Python 3.12, uv 0.13.12, and GNU Make.

```sh
uv sync --locked
make run
make check
make bench
```

`make run` trains the frozen model recipe, evaluates the historical and fresh holdouts, and measures three offline audit arms against a temporary SQLite ledger. It writes `reports/latest/model.json`, `metrics.json` and `report.html`. `make bench` adds repeated 90-second warm loads and writes `reports/expanded/`. The installed runtime completes both without external services. `voiceguard run` exercises the service's upload, review and WebSocket workflow.

The checked-in [empirical report](reports/report.html) and [machine-readable results](reports/metrics.json) record the measured workload, limitations and verification. `voiceguard policy validate` prints the runtime policy fingerprint.

To reproduce model selection separately from final evaluation, run `uv run --locked python -m voiceguard.corrective --select reports/selection.json`. The candidate was frozen before the fresh holdout was written. Phase 4 commit `cf170c6` retains the original evaluation and cold-load measurements.

## Serve the console

```sh
uv run --locked voiceguard serve --demo
```

Open `http://127.0.0.1:8763/` and select **Use local demo key**. For an authenticated workspace, set `VOICEGUARD_API_KEY` or provide a YAML file with named principals and role assignments.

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

## Optional services

Install pinned extras using `uv sync --locked --extra postgres --extra redis --extra kafka`. Set `VOICEGUARD_POSTGRES_DSN` or `VOICEGUARD_REDIS_URL` to enable the corresponding adapter. Kafka requires both `VOICEGUARD_KAFKA_BOOTSTRAP` and `VOICEGUARD_KAFKA_SPOOL`. Only immutable spool references, checksums and opaque partition fingerprints travel through Kafka. The spool is managed by the upstream operator. Redis stores expiring monitor summaries for replay verification.

The optional HTTPS judge requires `enable_judge: true` and `VOICEGUARD_JUDGE_ENDPOINT`, `VOICEGUARD_JUDGE_MODEL`, and `VOICEGUARD_JUDGE_KEY`. The endpoint receives typed, allowlisted vocabulary projections. The offline workspace requires none of these credentials.

## Container

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 voiceguard run --output /tmp/demo
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 \
  --entrypoint /app/.venv/bin/python voiceguard -m voiceguard.phase4_report --output /tmp/phase4
```

For a browser deployment, run `serve` with an explicit API key on a trusted network and a writable volume for the ledger. Read [the specification](SPEC.md), [dataset provenance](data/DATASETS.md), [historical Phase 3 results](reports/phase3_review.json), and [engineering defect log](AI_LOG.md).
