# VoiceGuard

VoiceGuard audits fintech voice conversations. Phase 3 provides a FastAPI service, a local reviewer console, incremental auditing, operational metrics, and optional PostgreSQL, Redis and Kafka integration.

## Run offline

Use Python 3.12, uv 0.13.12, and GNU Make.

```sh
make run
make check
make benchmark
```

`make run` trains the contextual candidate, uploads and audits a sample, records a review, and finishes a WebSocket call against an embedded FastAPI service. It writes the model and machine results under `reports/phase3/`. It requires no external services or API requests after dependency installation. `make benchmark` compares both model revisions on a fresh holdout and times equal paced workloads plus the repeated-call capacity arm.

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
model: reports/phase3/model.json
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
uv run --locked voiceguard audit data/sample_calls.jsonl --db reports/audit.db --model reports/phase3/model.json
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
```

For a browser deployment, run `serve` with an explicit API key on a trusted network and a writable volume for the ledger. Read [the specification](SPEC.md), [dataset provenance](data/DATASETS.md), [evaluation and benchmarks](reports/phase3_review.json), and [engineering defect log](AI_LOG.md).
