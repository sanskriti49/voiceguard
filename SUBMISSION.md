# Problem 4 — AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Sanskriti Gupta

**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10336

**GitHub Repository Link:** https://github.com/sanskriti49/voiceguard

**Target Commit Hash:** `ad324e49df35765b344f5e7392a0eb847d5f06db`

This SHA identifies the frozen implementation. The final submission commit differs only in submission metadata; its exact SHA is provided separately to the coordinator.

## 1. Problem Definition

A collections voice agent can fail in what it says (threats, leaked OTPs), does (charging without consent) or when (asking for money after "stop calling me"). I must audit 100,000 calls a day, keep confirmed evidence when data is incomplete, and never let transcript words grant authority. At 40 turns per call: 46.3 turns/s on average, 463 turns/s at a 10× peak.

## 2. Solution Approach with Use Case

1. An operator uploads or streams calls with trusted account and authority events.
2. VoiceGuard orders events, applies rules, state machines and optional classifiers.
3. A reviewer checks the verdict and redacted evidence, then confirms, dismisses or escalates.

A payment request after "stop calling me" is a confirmed violation; "we're going to have you arrested" matches no exact rule, so it goes to a human.

Trade-off: only exact, defensible rules confirm violations; classifiers widen coverage but can only ask a person to look.

## 3. User Interface Design

The console accepts transcripts, JSON or files. Each call shows its verdict, completeness, a redacted timeline with highlighted evidence, rule state changes and review buttons; confirmed findings look different from model signals.

## 4. System Architecture & Technical Approach

Rules check ordered turns, tool calls and account data. Time-based obligations (verify first, stop after opt-out, hand off distress, respect consent) are finite-state machines with bounded memory; money is integer paise. Ingestion removes duplicates and never guesses order.

Seven logistic-regression heads over word/character TF-IDF use the speaker and two previous turns, with calibrated thresholds chosen on development data. Sparse linear models are deterministic and take milliseconds on a CPU. Narrow review cues cover gaps like physical threats without retraining.

Bounded worker lanes are keyed by call; process workers have hard timeouts. SQLite WAL transactions store admission, checkpoints and results.

## 5. Invariants, Concurrency & Edge Conditions

- Only structured authority events for the call's account grant verification, consent or handoff.
- Consent covers one account and tool; its cap limits the total charged.
- Conflicting duplicates or uncertain order never grant authority.
- An incomplete audit is never `CLEAN`; confirmed critical findings win.
- Receipts follow commits, retries are idempotent and streams can't skip gaps.

Tests cover spoofed authority, shuffled or resent events, split charges, timeouts, crashes, redaction, interrupted streams and failed transactions.

## 6. Empirical Benchmarks & Performance Metrics

All 185 tests, Ruff, strict mypy and `uv lock --check` pass. The one-command run took 101.7 s on Windows (revision `87d4770`, [validation](reports/submission_validation.json)).

Peak trials ([1](reports/final/peak1.json), [2](reports/final/peak2.json)): Windows 11, i5-1135G7, four warm processes, SQLite `synchronous=FULL`, 25 s at 463.92 offered turns/s; all 11,624 events committed.

| Trial | Warm turns/s |    p95 |    p99 | Peak RSS |
| ----- | -----------: | -----: | -----: | -------: |
| 1     |       460.64 | 201 ms | 267 ms |  689 MiB |
| 2     |       453.12 | 296 ms | 612 ms |  691 MiB |

On a 92-call synthetic holdout ([final.json](reports/final/final.json)), rules alone caught 2/46 violations, flagging no innocent calls. With classifiers: 31/46 anchored recall, 31/37 precision, 13/46 innocent calls reviewed, but only 2/144 long ordinary calls ([long.json](reports/final/long.json)). Critical rules scored 12/12. An earlier model had seen this holdout. The threat cue kept these results identical, raised threat probes reaching review from 9/20 to 19/20 and added no latency ([threat_cue.json](reports/final/threat_cue.json)).

## 7. Trade-Off Analysis & Scalability Limits

Warm workers kept up with 453–461 of 464 offered turns/s; 12 s of start-up cut whole-job throughput to ~295. The peak used ~1.5 cores and 6–7 ms median SQLite commits at ~13 calls/s, so another 10× needs ~15 cores and nearly saturates the single writer. Remedy: split calls across coordinators using the PostgreSQL and Kafka adapters (smoke-tested only).

Classifiers trade recall for review load: turn-level recall on tricky paraphrases is 38%. I rejected a retrain that lost distress and injection detections. Real calls, day-long runs and sustained streaming are untested.

## 8. AI Assistance Audit Log

I used Codex (GPT-6) and Claude for implementation, testing and review. Early AI-written ingestion kept the first of two conflicting account records, so authority depended on arrival order; conflicts now clear the fields and mark the audit incomplete. Review caught consent caps applied per charge, not in total; fixed and tested. Claude's first threat cue flagged "we do not send anyone to your home" because the negation sat inside the match; it now checks the match too ([AI_LOG.md](AI_LOG.md)).
