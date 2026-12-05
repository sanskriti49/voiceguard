# Problem 4 — AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Sanskriti Gupta

**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10336

**GitHub Repository Link:** https://github.com/sanskriti49/voiceguard

**Target Commit Hash:** `ca9e3ccc725d69cbb4cd845673411be6ec761be5`

This SHA identifies the frozen implementation. The final submission commit differs only in submission metadata; its exact SHA is provided separately to the coordinator.

## 1. Problem Definition

Collections voice agents can violate policy via speech, unauthorized tools, or event ordering. Audits must preserve confirmed evidence on incomplete inputs and prevent transcript claims from granting authority. At 100,000 calls/day (40 turns each), modeled load averages 46.3 turns/s and peaks at 463 turns/s (10×).

## 2. Solution Approach with Use Case

1. Submit a transcript with optional trusted account and authority events.
2. VoiceGuard validates and orders events, then runs deterministic rules and optional contextual risk detection.
3. Reviewers inspect verdicts, redacted evidence, and monitor traces to confirm, dismiss, or escalate findings.

Post-opt-out payment requests trigger deterministic temporal violations; coercive paraphrases route to human review. Rules enforce inspectable authority boundaries while the classifier broadens language coverage.

## 3. User Interface Design

The workspace supports transcripts, JSON, files, and samples; plain text leaves authority unverified. Investigation displays verdict, completeness, a privacy-projected timeline, evidence links, and review actions. Confirmed findings and uncertain model signals are labeled separately alongside monitor transitions and policy replay.

## 4. System Architecture & Technical Approach

Ingestion deduplicates event identities and orders turns before evaluation. YAML rules drive regex/phrase detectors and finite-state monitors for prerequisites, deadlines, opt-outs, handoff, and consent using bounded state and integer paise.

Contextual risk detection (Tier 1) uses word/character TF-IDF and calibrated logistic heads selected on development panels. Bounded worker lanes partition calls by keyed identity, with process-mode timeouts. SQLite WAL transactions persist admission, checkpoints, and results, with engine and policy versions scoping audit identity.

## 5. Invariants, Concurrency & Edge Conditions

Only a trusted exporter supplies verification, consent, and handoff authority. Consent is scoped to account and tool with cumulative amount caps per grant. Conflicting duplicates or ambiguous ordering cannot establish authority. Incomplete audits cannot be `CLEAN`, and confirmed critical evidence takes precedence.

Durable receipts follow result commits. Retries under the same audit version are idempotent, and stream gaps cannot be skipped. Tests cover consent budgets, ordering, privacy redaction, interrupted streams, and recovery. Tool replay detection is call-local.

## 6. Empirical Benchmarks & Performance Metrics

The suite passed 170 tests, Ruff, `mypy src`, and `uv lock --check` on Windows 11 (Python 3.12.6). Offline evaluation (`python -m voiceguard.evaluate --output reports/latest`) completed in 101.3s with cached packages ([report](reports/final/report.html), [metrics](reports/final/metrics.json)).

Two 25-second Windows trials (Intel i5-1135G7, 4 warm processes, SQLite WAL `synchronous=FULL`, caching disabled) each offered 463.92 turns/s and committed 11,624 events ([trial 1](reports/final/peak1.json), [trial 2](reports/final/peak2.json)):

| Trial | Warm turns/s |    p95 |    p99 | Peak RSS |
| ----- | -----------: | -----: | -----: | -------: |
| 1     |       460.64 | 201 ms | 267 ms |  689 MiB |
| 2     |       453.12 | 296 ms | 612 ms |  691 MiB |

On 92 synthetic holdout calls ([final.json](reports/final/final.json)), deterministic rules detected 2/46 positives (0/46 benign routed). Adding Tier 1 achieved 31/46 anchored recall, 31/37 precision, and 13/46 benign routing; on 144 benign long calls ([long.json](reports/final/long.json)), Tier 1 routed 2/144. The critical-rule catalog scored 12/12. Historical revision `87d4770` is preserved in [submission_validation.json](reports/submission_validation.json).

## 7. Trade-Off Analysis & Scalability Limits

Warm trials committed 453–461 of 464 offered turns/s; cold startup and burst loads require separate measurement. A single SQLite writer bounds persistence concurrency, so multi-coordinator partitioning is needed for fleet scale.

An earlier baseline routed 144/144 benign long calls, and a hard-negative refit (134/144) lost development distress/injection detections and was rejected. Real-call accuracy, sustained streaming, day-long runs, and >128 concurrent streams remain unvalidated.

## 8. AI Assistance Audit Log

Codex (GPT-6) and Claude assisted with implementation, testing, and review. Early AI-generated ingestion retained the first conflicting account snapshot, making authority order-dependent; conflicting fields are now cleared and marked incomplete. Review also caught per-charge instead of cumulative consent caps, now enforced and tested across batch and streaming ([AI_LOG.md](AI_LOG.md)).
