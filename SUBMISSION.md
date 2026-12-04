# Problem 4 — AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Sanskriti Gupta
**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10336
**GitHub Repository Link:** https://github.com/sanskriti49/voiceguard
**Target Commit Hash:** `87d477083da9f10d08b0512b93d8e149538a3c75` (tested implementation)

## 1. Problem definition

Audit 100,000 fintech collection calls per day for unsafe actions and policy violations. At 40 turns per call, the modeled load is 46.3 turns/s on average and 463 at 10×.

## 2. Solution approach

1. An operator uploads JSON, JSONL or CSV, or streams events over REST or WebSocket.
2. Ingestion deduplicates by event ID, orders events and quarantines conflicts. Ambiguous order disables order-sensitive checks.
3. **Tier 0** runs versioned YAML rules for identifiers, speech, ledger claims, tool arguments and temporal obligations.
4. **Tier 1** adds optional contextual review signals using TF-IDF and logistic heads.
5. Audits commit atomically to a SQLite WAL ledger with redacted evidence, monitor traces and review history.

Trade-off: deterministic confirmation for anything actionable; recall-first human review for context.

## 3. User interface

The authenticated console shows active tiers, evidence, review history, policy replay and drift. [README.md](README.md) gives Windows-compatible setup and run commands.

## 4. Architecture

Bounded finite-state monitors track obligations over ordered events. Integer paise give exact money comparisons. Batch and streaming share matching and transitions. Keyed call IDs partition bounded worker lanes, with enforceable timeouts in process mode. The engine version scopes job IDs and stream receipts so an upgrade triggers fresh audits from the original input.

## 5. Invariants and edge conditions

- Verification, consent and handoff require structured events from the trusted exporter.
- A consent grant bounds the **cumulative** amount drawn; each idempotency key draws once.
- Duplicate idempotency keys, cross-account, unknown or malformed tool calls are critical.
- CLEAN implies a complete audit. Missing evidence in a complete feed proves a violation; in an incomplete feed it yields an unresolved check.
- Conflicting duplicates, ambiguous order and detector or regex timeouts fail closed while preserving confirmed evidence.
- A result is durable only after commit. Duplicate finishes under the same audit version return the same receipt. Stream gaps are never skipped.
- Ledger: `received = rejected + duplicate + pending + audited + dead_lettered`.

Tests cover deadlines, retransmission, crashes, split identifiers, redaction and batch/stream equivalence.

## 6. Empirical results

**163 automated tests passed.** The single-command evaluation took 102 seconds from a clean Git checkout on Windows with cached dependencies. The frozen 92-call synthetic holdout had 46 positive and 46 benign calls. Tier 1 with rules detected 84.8% of the labeled targets at 62.9% precision at the evidence event, and routed 43/46 benign calls. Tier 0 detected 4.3% of the contextual targets and routed 0/46 benign calls. Both found all 12 critical-rule targets in the separate safety catalog.

On 144 benign 16–58-turn calls, Tier 1 routed all 144. A strong-only diagnostic still routed 143 and missed more labeled targets, so the reviewed configuration retains the frozen thresholds. [Routing evidence and limitations](SPEC.md#tier-1-review-routing-validation)

Two 60-second trials per arm used Linux Docker on an i5-1135G7 with 4 CPU and 4 GiB limits, Python 3.12.12 and SQLite WAL with `synchronous=FULL`. At 46.7 offered turns/s the batch pipeline kept pace. At 463.2 offered turns/s, four warm processes committed 461.3–463.0 turns/s with 187–219 ms p99 and at most 853 MiB sampled aggregate RSS. Three-second batches raised p99 to 1.18–1.79 s. A separate overload run built a 734-event backlog and recovered. Across seven trials, all 177,574 events committed and all 610 injected critical targets were confirmed. [Benchmark protocol](SPEC.md#final-docker-load-verification)

## 7. Trade-offs and scalability limits

- At 10× average load (463 turns/s), the warm batch process pool kept pace, with tail latency rising under burst queueing. Worker startup raises end-to-end latency, and one SQLite writer bounds parallel persistence. Partition by call key across coordinators to scale capacity.
- Live streaming has per-principal admission limits and a 128-stream ceiling per instance. At three minutes per call, the modeled average implies about 208 simultaneous calls, requiring multiple coordinators. Sustained production streaming and retention remain unvalidated.
- Tier 0 misses paraphrases. Tier 1 needs independently labeled calls to measure a realistic review budget. Tool replay detection is call-local.

## 8. AI assistance audit log

Codex (GPT-6) and Claude assisted with implementation, tests and review. AI-generated ingestion kept the first conflicting account snapshot, so evidence depended on row order. The fix clears disputed fields and marks the audit incomplete. A regression also catches the earlier per-charge consent bug. [AI_LOG.md](AI_LOG.md)
