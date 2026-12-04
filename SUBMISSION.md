# Problem 4 — AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Sanskriti Gupta
**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10336
**GitHub Repository Link:** https://github.com/sanskriti49/voiceguard
**Target Commit Hash:** [7–40 character SHA of the frozen commit]

## 1. Problem definition

Audit autonomous fintech collection calls (100,000/day, ~40 turns: 46.3 turns/s average, 463 turns/s at 10×) for policy violations and unsafe actions, and prove structural safety invariants. Authority for an action (verification, consent, handoff) comes from a trusted system feed, never from the transcript.

## 2. Solution approach

1. An operator submits a batch (JSON/JSONL/CSV) or streams events over REST or WebSocket.
2. Ingestion deduplicates by event ID, establishes a total order, and quarantines conflicts. An ambiguous order disables order-sensitive checks instead of guessing.
3. **Tier 0** (deterministic): versioned YAML policy with PII/split-identifier detection, phrase rules, claim-vs-ledger checks, tool-argument auditing and six finite-state temporal monitors.
4. **Tier 1** uses TF-IDF and logistic heads to add optional contextual review signals. Trusted authority still comes from structured events.
5. Verdicts (`CLEAN/REVIEW/VIOLATION/CRITICAL/UNAUDITED`) commit atomically to a SQLite WAL ledger; reviewers see evidence spans on redacted text, monitor traces and immutable review history.

Trade-off: deterministic confirmation for anything actionable; recall-first human review for context.

## 3. User interface

The authenticated console shows the active tier, redacted evidence, review history, policy replay and drift. A fresh checkout can train the model and start the console using the Windows-compatible commands in [README.md](README.md).

## 4. Architecture

Temporal rules use finite-state monitors over ordered events, with bounded state and integer paise. Batch and streaming share transitions and clause matching. Keyed call IDs partition bounded worker lanes, and process workers allow enforced timeouts. SQLite WAL transactions commit admission, checkpoints and results. Audit engine and configuration versions namespace job IDs and stream receipts, so upgraded semantics trigger fresh audits from the original input.

## 5. Invariants and edge conditions

- Transcript text cannot grant verification, consent or handoff.
- A consent grant bounds the **cumulative** amount drawn; each idempotency key draws once.
- Duplicate idempotency keys, cross-account, unknown or malformed tool calls are critical.
- CLEAN implies a complete audit. Missing evidence in a complete feed proves a violation; in an incomplete feed it yields an unresolved check.
- Conflicting duplicates, ambiguous order and detector or regex timeouts fail closed while preserving confirmed evidence.
- A result is durable only after commit. Duplicate finishes under the same audit version return the same receipt. Stream gaps are never skipped.
- Ledger: `received = rejected + duplicate + pending + audited + dead_lettered`.

Tests cover deadline boundaries, reordering, retransmission, worker crashes, split identifiers, export privacy and stream/batch equivalence.

## 6. Empirical results

**163 automated tests passed.** The frozen 92-call synthetic holdout had 46 positive and 46 benign calls. Tier 1 with rules detected 84.8% of the labeled targets at 62.9% precision at the evidence event, and routed 43/46 benign calls. Tier 0 detected 4.3% of the contextual targets and routed 0/46 benign calls. Both found all 12 critical-rule targets in the separate safety catalog.

On 144 benign 16–58-turn calls, Tier 1 routed all 144. A strong-only diagnostic still routed 143 and missed more labeled targets, so the reviewed configuration retains the frozen thresholds. [Routing evidence and limitations](SPEC.md#tier-1-review-routing-validation)

On Windows 11 with an i5-1135G7, Python 3.12.6, SQLite WAL with `synchronous=FULL` and four prestarted workers, two matched 25-second synthetic trials offered 463.9 turns/s. Median warm commit throughput was 460.9 turns/s (prior 460.6). Offer-to-commit p99 ranged from 271–340 ms (prior 245–413 ms). Each trial committed all 11,624 events. [Benchmark protocol](SPEC.md#current-windows-regression-check)

## 7. Trade-offs and scalability limits

- At 10× average load (463 turns/s), the warmed batch trials sized the local processing path. The single SQLite writer and Tier 1 inference are scaling constraints. Partition by call key across coordinators and measure each partition's backlog and commit latency before increasing load.
- Live streams are capped at 128 per instance. Sustained voice concurrency and longer-term backlog remain unvalidated.
- Tier 0 misses paraphrases. Tier 1 needs independently labeled calls to measure a realistic review budget. Tool replay detection is call-local.

## 8. AI assistance audit log

Codex (GPT-6) and Claude assisted with implementation, tests and review. Flawed AI output: early ingestion kept the first of two conflicting account snapshots, making evidence depend on row order; conflicting fields are now cleared and the audit marked incomplete. A later review found the consent cap enforced per charge, so repeated sub-cap charges exceeded the grant; the monitor now tracks a cumulative budget. See [AI_LOG.md](AI_LOG.md).
