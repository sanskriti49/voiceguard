# VoiceGuard

VoiceGuard audits fintech voice conversations for the Yubi Engineering Campus Challenge, Problem 4. Phase 2 adds durable batch processing, contextual classifiers and optional adjudication to the Phase 1 engine.

## Run offline

Use Python 3.12, uv 0.13.12 and GNU Make.

```sh
make run
make check
make benchmark
```

`make run` prepares local data, trains and calibrates seven classifiers, audits the sample and labeled catalog calls through SQLite, and writes the model and reports under `reports/`. Repeating the command with identical accepted input reuses committed results. The model and calibration run remain offline. On Windows with uv installed through Python, pass `"UV=python -m uv"` to Make.

## Audit and recover

```sh
uv run --locked voiceguard audit data/sample_calls.jsonl
uv run --locked voiceguard policy validate
uv run --locked voiceguard train --output reports/model
uv run --locked voiceguard audit data/sample_calls.jsonl --db reports/audit.db --model reports/model/model.json
uv run --locked voiceguard dlq retry data/sample_calls.jsonl --db reports/audit.db --model reports/model/model.json
```

The first audit command preserves the Phase 1 deterministic JSON interface. Set `--db` for the durable unified verdict, and add `--model` for contextual inference. Use `--mode process --workers 2 --queue 8 --timeout 5` for enforceable process-worker deadlines. Exit codes are 0 for completed batches, 1 for incomplete audit or ingestion, and 2 for configuration or transaction errors. A completed call can have confirmed violations.

Keep the exact upstream input until the durable checkpoint reaches a terminal state. Relaunch the same command after interruption to resume pending calls. `dlq retry` reopens dead jobs for the same upstream bytes, policy, model and judge configuration. It leaves previously committed successful jobs deduplicated.

The optional HTTPS judge is disabled until `--judge` is given with `VOICEGUARD_JUDGE_ENDPOINT`, `VOICEGUARD_JUDGE_MODEL`, and `VOICEGUARD_JUDGE_KEY`. Configure a Chat Completions-compatible endpoint you are authorized to use. Requests contain a bounded, allowlisted transcript projection. `--judge-high` also samples high-severity findings. Override individual calibration bands with `--thresholds FILE`, for example a JSON file with `{"coercion":[0.30,0.70]}`. Contextual predictions route to review by default. `--promote-contextual` explicitly permits high-confidence Tier 1 signals to trigger a violation. The mock and HTTP test transports are integration fixtures.

## Container

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
```

The pinned non-root image also supports offline training and durable audit on a writable volume or tmpfs. See [the implementation contract](SPEC.md), [data provenance](data/DATASETS.md), and [AI assistance and defect log](AI_LOG.md).
