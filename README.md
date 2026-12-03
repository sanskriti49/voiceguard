# VoiceGuard

VoiceGuard is an offline deterministic auditor for the Yubi Engineering Campus Challenge, Problem 4. Phase 1 evaluates fintech voice transcripts and tool events against illustrative policies.

## Run locally

Install Python 3.12, uv 0.13.12 and GNU Make. From the repository root:

```sh
make run
```

On Windows with uv installed through Python, use `make run "UV=python -m uv"`. The same audit runs without Make:

```sh
python -m uv run --locked voiceguard audit data/sample_calls.jsonl
python -m uv run --locked voiceguard policy validate
```

Use `make check` for tests, lint, formatting and type checks. Use `make benchmark` for the synthetic throughput benchmark. For a container run:

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
```

## Audit a file

```sh
uv run --locked voiceguard audit calls.jsonl --policy policies/default.yaml
```

Input is UTF-8 JSON, JSONL or CSV. Start with [the samples](data/sample_calls.jsonl) and [input and policy contracts](SPEC.md). The CLI returns 0 for a completed batch, including confirmed violations. It returns 1 when evidence, processing or ingestion is incomplete, and 2 for CLI or policy errors. Results include preliminary call status, policy fingerprint, reason codes and source offsets. Treat transcripts and trusted event feeds as sensitive.

Data flows from bounded ingestion and canonical ordering into normalization, Tier 0 checks, temporal monitors and tool checks. The output schema exports only batch-local references, reason codes, offsets and policy information. See [the engineering write-up](SUBMISSION.md) and [the AI assistance log](AI_LOG.md).
