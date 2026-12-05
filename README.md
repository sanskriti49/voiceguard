# VoiceGuard

**An auditing workspace for AI voice-agent conversations in fintech collections.**

VoiceGuard evaluates transcripts and structured events against a versioned safety policy. It combines deterministic checks with optional contextual classifiers, then gives reviewers a durable record of findings, evidence and decisions.

For Yubi Engineering Campus Challenge Problem 4, the modeled workload is **100,000 calls per day**. At an assumed 40 turns per call, that is approximately **46.3 turns per second** on average and **463 turns per second** at a 10× peak. The measured batch workload and its limits are described below.

## What it does

- Audits JSON, JSONL and CSV batches or incremental REST and WebSocket streams.
- Checks opt-outs, disclosures, sensitive identifiers, account claims and tool invocations against a configurable YAML policy.
- Tracks verification, consent, handoff and other temporal obligations across ordered events.
- Adds optional contextual signals for human review using locally trained classifiers.
- Records results, redacted evidence, monitor traces and review decisions in a SQLite ledger.
- Supports authenticated operator, reviewer and viewer roles, policy replay, operational metrics and drift monitoring.

## Quick start

Use Python 3.12 and uv 0.13.12 from the repository root. These commands work in Git Bash, PowerShell and POSIX shells.

Install the pinned dependencies. The first setup may need network access.

```sh
uv sync --locked
```

**One-command evaluation**

```sh
uv run --locked python -m voiceguard.evaluate --output reports/latest
```

This fits the selected model, evaluates the synthetic panels and runs sample audit measurements. It writes `model.json`, `model_card.json`, `metrics.json` and `report.html` under `reports/latest/`. After dependencies are cached, add `--offline` immediately after `--locked`. In a previous clean Windows checkout, this workflow completed in 102 seconds with cached packages. That timing applies to the tested revision documented in [submission validation](reports/submission_validation.json).

Start the local console with the generated model:

```sh
uv run --locked --offline voiceguard serve --demo --model reports/latest/model.json --db reports/demo.sqlite3
```

Open [http://127.0.0.1:8763/](http://127.0.0.1:8763/) and select **Use demo key**. The generated model is ignored by Git. To generate it separately, run `uv run --locked --offline voiceguard train --recipe final`. With no model configured, the service runs Deterministic Policy Engine (Tier 0) checks.

## Architecture

```mermaid
flowchart LR
    A["Batch file or event stream"] --> B["Validate, deduplicate and order"]
    B --> C["Tier 0 policy and temporal monitors"]
    B --> D["Tier 1 contextual classifiers"]
    C --> E["Aggregate evidence and verdict"]
    D --> E
    E --> F["SQLite ledger<br/>results, redacted evidence, trace"]
    F --> G["Reviewer console and API"]
    H["Trusted account and authority events"] --> B
    I["Versioned YAML policy"] --> C
```

A trusted exporter supplies account snapshots and authority events. Transcript text is treated as conversation data. Optional PostgreSQL, Redis, Kafka and HTTPS judge adapters extend the local setup.

## Audit workflow

1. An operator submits a file, enters a conversation, or streams ordered events.
2. Ingestion validates records, removes identical retransmissions and quarantines conflicting event identities. Ambiguous ordering leaves affected checks unresolved.
3. Tier 0 evaluates policy rules and maintains temporal state. Tier 1 scores eligible turns when a model is loaded.
4. The aggregator produces a call verdict and retains findings, evidence and unresolved checks. A durable acknowledgement follows the ledger commit.
5. A reviewer investigates the retained privacy projection, records decisions and can replay checks supported by retained metadata.

Verdicts are `CLEAN`, `REVIEW`, `VIOLATION`, `CRITICAL` and `UNAUDITED`. A confirmed critical finding takes precedence. A confirmed violation can coexist with an incomplete audit. Model signals normally route to review, and the CLI also exposes an explicit contextual promotion option.

## Detection and temporal verification

Tier 0 uses versioned policy rules, phrase and identifier detection, account checks, tool-argument validation and finite-state monitors. Its temporal rules cover prerequisites, deadlines, handoff obligations, prohibited sequences, counts and scoped consent. Amounts use integer paise.

Tier 1 uses shared word and character TF-IDF features with logistic classifier heads and calibrated thresholds. Speaker role and preceding turns provide context. A model distress signal can open a conditional handoff check. Its uncertainty remains visible to the reviewer. The optional external LLM judge (`HttpJudge`) can add advisory AI-assisted adjudication evidence; offline evaluations use `MockJudge` solely to verify integration wiring.

## Safety and reliability

- Verification, consent, recipient authority and successful handoff require structured events from a trusted source.
- A consent cap applies to the cumulative amount under a grant. A repeated idempotency key is tracked, and tool replay checks operate within a call.
- An incomplete audit cannot be `CLEAN`. Confirmed evidence survives unresolved checks and supported retry paths.
- Batch and streaming share policy and monitor logic. Stream gaps cannot be skipped, and a repeated terminal finish returns its durable receipt within the same audit configuration.
- Audit configuration and engine version contribute to durable job identity. Re-auditing after a semantic change requires the original input.
- Stored conversation evidence uses a privacy projection. Policy replay reports checks that need evidence no longer retained.

See [SPEC.md](SPEC.md) for exact input, ordering, authority, persistence and recovery contracts.

## Technology choices

| Component | Choice | Role |
| --- | --- | --- |
| API and validation | Python, FastAPI, Pydantic | Typed batch and stream interfaces |
| Policy | YAML and finite-state monitors | Versioned, inspectable rules and bounded temporal state |
| Contextual detection | scikit-learn, NumPy and SciPy | Offline TF-IDF and logistic inference |
| Ledger | SQLite WAL | Transactional local admission, results and review history |
| Workers | Bounded threads or processes | Independent call processing and process-mode timeouts |
| Console and metrics | Browser UI and Prometheus | Investigation, review and operational visibility |

## Measured results

The following results are from **tested implementation `87d4770`**, recorded before the current uncommitted checkout changes. They are evidence for that tested revision, so rerun the evaluation to assess the current code.

Two 60-second trials per arm used Linux Docker on an Intel i5-1135G7, a 4-CPU/4-GiB limit, Python 3.12.12 and SQLite WAL with `synchronous=FULL`. Peak and burst trials used four prestarted processes and disabled whole-row inference caching. Latency runs from scheduled offer to durable commit.

| Synthetic batch workload | Offered turns/s | Committed turns/s during offers | p99 latency | Peak aggregate RSS |
| --- | ---: | ---: | ---: | ---: |
| Average, two threads | 46.7 | 46.7 | 112–121 ms | 171–300 MiB |
| Peak, four processes | 463.2 | 461.3–463.0 | 187–219 ms | 828–853 MiB |
| Three-second bursts | 463.2 | 463.2 | 1.18–1.79 s | 845–851 MiB |

Across seven finite trials, all 177,574 accepted events committed and all 610 injected unauthorized-charge and OTP targets were confirmed at their expected events. Peak throughput includes prestarted workers. The two peak runs averaged 378–384 turns/s over the full job including parsing, admission and worker startup. [Per-trial data](reports/submission_validation.json) · [Protocol and workload](SPEC.md#final-docker-load-verification)

The same revision's 92-call synthetic holdout contained 46 positive and 46 paired benign calls. An anchored hit requires the expected category at the labeled event.

| Configuration | Anchored recall | Anchored precision | Benign calls routed |
| --- | ---: | ---: | ---: |
| Tier 0 | 2/46 | 2/2 | 0/46 |
| Tier 0 + Tier 1 | 39/46 | 39/62 | 43/46 |

The deterministic critical-rule catalog was detected 12/12. A separate long-call synthetic workload routed 144/144 benign calls with Tier 1 enabled. These small, authored cohorts show high review demand and do not establish real-world accuracy. [Evaluation details](SPEC.md#tier-1-review-routing-validation)

## Tests and reproducibility

```sh
uv lock --check
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src
```

The checked-in validation records 163 passing tests for the tested revision. The suite exercises authority boundaries, consent, ordering, redaction, worker recovery, durable receipts and batch/stream behavior. `make check` runs the test, lint, formatting and type checks when GNU Make is available.

Build and run the container:

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
```

To generate and load Tier 1 inside a read-only container, provide writable temporary storage:

```sh
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 \
  --entrypoint /bin/sh voiceguard -c 'voiceguard train --recipe final --output /tmp/model && voiceguard audit data/sample_calls.jsonl --db /tmp/audit.db --model /tmp/model/model.json'
```

For Git Bash on Windows, prefix Docker commands that pass Linux paths with `MSYS2_ARG_CONV_EXCL='*'`. The image uses digest-pinned bases and runs as a non-root user. `make run` is the offline equivalent of the evaluation workflow, and `make bench` runs the expanded load study.

## Limits and scaling

- Tier 1 can produce false contextual signals on ordinary dialogue and route many benign calls to review. Calibration and usefulness on independently labeled real calls remain unvalidated.
- The reported capacity is a finite, local **batch** measurement using synthetic calls. It does not prove day-long operation, production traffic performance or production-scale streaming.
- The default per-principal limit is 600 messages per minute and an instance allows at most 128 live streams. Higher concurrency requires admission planning and partitioning across coordinators.
- SQLite uses a single writer per ledger. Worker startup, queueing, storage capacity and retention affect end-to-end performance.
- Text-only input cannot establish account facts or authority. Tool replay detection is call-local. Raw audio transcription and real-world model calibration are outside the demonstrated evaluation.

## Advanced operation

A service configuration can set the database, policy, model, worker settings and principals. See [service.example.yaml](service.example.yaml). Set `VOICEGUARD_API_KEY` or configure named principals with `operator`, `reviewer` or `viewer` roles. An explicit `--model` takes precedence over `VOICEGUARD_MODEL` and the YAML model setting.

```sh
uv run --locked voiceguard serve --config service.yaml
uv run --locked voiceguard audit data/sample_calls.jsonl --db reports/audit.db --model reports/latest/model.json
uv run --locked voiceguard policy validate
uv run --locked voiceguard dlq retry data/sample_calls.jsonl --db reports/audit.db
uv run --locked voiceguard replay AUDIT_ID --db reports/audit.db
uv run --locked voiceguard report --db reports/audit.db
```

Send an API key in `X-API-Key` or a bearer token. Submit a raw body to `POST /ingest?format=jsonl`, or use `POST /ingest/turn` and `/ws/stream` for `start`, `event` and `finish` envelopes. Browser WebSocket clients use the `voiceguard.v1` and `key.<API_KEY>` subprotocols. See [SPEC.md](SPEC.md) for the full protocol.

Optional adapters use pinned extras:

```sh
uv sync --locked --extra postgres --extra redis --extra kafka
```

Configure PostgreSQL and Redis with `VOICEGUARD_POSTGRES_DSN` and `VOICEGUARD_REDIS_URL`. Kafka requires `VOICEGUARD_KAFKA_BOOTSTRAP` and `VOICEGUARD_KAFKA_SPOOL`; the upstream operator retains the spool. The HTTPS judge requires `enable_judge: true` and the `VOICEGUARD_JUDGE_ENDPOINT`, `VOICEGUARD_JUDGE_MODEL` and `VOICEGUARD_JUDGE_KEY` environment variables.

## Further reading

- [Submission write-up](SUBMISSION.md) and [implementation specification](SPEC.md)
- [Final evaluation report](reports/final/report.html), [final metrics](reports/final/metrics.json), [final holdout](reports/final/final.json), [long-call routing](reports/final/long.json), and [warm peak trials](reports/final/peak1.json) ([trial 2](reports/final/peak2.json))
- [Historical validation data (87d4770)](reports/submission_validation.json) and [historical empirical report](reports/report.html)
- [Dataset provenance](data/DATASETS.md) and [AI assistance and defect log](AI_LOG.md)
