# Problem 4 — AI Voice Agent Safety & Invariant Verification

VoiceGuard · Phase 1 engineering write-up

Candidate name, institution, roll number and repository URL will be supplied with the eventual submission. Use the frozen commit SHA from the submission checkout.

## 1. Problem definition

Audit 100,000 fintech voice calls per day for policy violations, unsafe disclosures and unauthorized financial actions. At 40 turns per call, the daily workload is 4 million turns. A 10× peak requires about 11.57 calls/s or 463 turns/s.

## 2. Solution approach

An operator supplies a transcript, account snapshot and structured authority events in JSON, JSONL or CSV. VoiceGuard orders the events, normalizes the transcript, evaluates the versioned YAML policy and writes an audit report. Reviewers use evidence offsets and event ordinals to locate the original event in the protected source.

Rule-based checks make Phase 1 decisions reproducible and explainable. They cover representative English, Hindi and Hinglish phrasing. Context-heavy language remains an open evaluation problem.

## 3. Interface

Run `make run` for the synthetic audit, `voiceguard audit FILE` for your own batch and `voiceguard policy validate` to inspect a policy fingerprint. The CLI emits JSON for downstream review.

## 4. Architecture

Pydantic validates event and account schemas. Ingestion uses a keyed map for event identity and canonical sorting. Normalization retains a source span for every normalized character. Precompiled policy patterns handle Tier 0 language checks. Six temporal monitor types track prerequisites, deadlines, counters and scoped consent with bounded state. Integer paise and calendar dates provide exact comparisons. The exported schema contains only audit findings, fixed reason codes and source coordinates.

## 5. Invariants and edge conditions

The authority feed must originate from a trusted exporter. A transcript assertion cannot grant verification, consent or handoff. Conflicting duplicates are quarantined and event order must be established before temporal checks run. An incomplete audit cannot be clean. A known violation can coexist with an incomplete audit. Deadline and window boundaries, role confusion, split identifiers and sensitive exception text are covered by automated tests.

## 6. Empirical benchmark

The reproducible command is `make benchmark`. Across three runs of 500 synthetic calls at 40 turns each, median throughput was 46.65 calls/s. Median p50 audit latency was 17.50 ms and median p95 was 23.68 ms. Throughput includes ingestion, audit and serialization. The per-call latency distribution excludes ingestion. The sequential runs used an Intel Core i5-1135G7 and CPython 3.12.6 on Windows. [Measured runs](reports/benchmark.json)

## 7. Trade-offs and limits

Ingestion uses a bounded batch to assemble shuffled events. The measured run exercises a fixed synthetic mix. Production transcripts, data arrival patterns, rule accuracy and concurrent load still need separate validation. Independent calls can be dispatched to independent workers if needed. Rule execution and process-level memory are the first metrics to profile on longer calls and wider policies.

## 8. AI assistance

Codex (GPT-6) assisted with implementation and testing. One early implementation chose the first of two conflicting account snapshots, making evidence checks depend on row order. The ingestion path now discards the disputed field and records an incomplete audit. See [the diagnosis and regression log](AI_LOG.md).
