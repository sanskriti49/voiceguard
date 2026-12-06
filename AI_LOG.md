# AI assistance log

Codex (GPT-6) assisted with implementation, test authoring, debugging and documentation. Claude assisted with the independent pre-submission review, fixes and regression tests described below. The regression tests use scenario inputs with explicit expected outcomes.

| Observed error | Diagnosis and fix |
| --- | --- |
| The first ingestion implementation kept the first account snapshot even when later rows supplied conflicting metadata. | First-writer wins could change authority and amount checks with input order. Conflicting envelope fields are cleared and the audit becomes incomplete. |
| The first event-limit guard rejected harmless retransmissions once the call reached the distinct-event limit. | Capacity was checked before event identity. Deduplication now precedes the distinct-event limit check. |
| The first split-identifier implementation packed an event ordinal into normalized text using a null separator. | Input could itself contain the separator. Explicit fragment fields now carry the event index and offsets without interpreting text as internal state. |
| The first mypy run reported five errors in the privacy scanner and YAML loader. | A match reused a string variable and the loader crossed untyped PyYAML methods. Dedicated match naming, narrow ignores and the correct optional node type resolve the failures. |
| The digit-grouping heuristic could collapse a bare ISO date at the end of a turn. | Hyphens also separate identifier groups. Normalization now preserves ISO-shaped date tokens, with a regression test for a turn ending directly on the date. |
| The first benchmark stopped on an incomplete audit without identifying the failing check. | The assertion discarded the call reference and reason codes. The benchmark now reports both on failure. All three measured reruns completed. The cause of the original incomplete audit remains unconfirmed. |
| The permutation test intermittently exceeded Hypothesis's default 200 ms deadline during a parallel Docker build. | The test checks ordering, and filesystem and policy-loading time varied. It now reuses the compiled policy and disables the deadline for that test alone. |


## Phase 2 review

| Observed error | Diagnosis and fix |
| --- | --- |
| The five-repeat Phase 1 workload stopped on call 345 with `detector_failed:THREAT`. | The old wrapper hid the exception type. Explicit timeout diagnostics now distinguish regex deadlines, and the native per-operation deadline is 100 ms. The exact cause of that original opaque failure is still unconfirmed. |
| A grouped card before final punctuation could evade detection. | The group boundary treated any period like a decimal separator. It now excludes a decimal suffix while allowing a final period. A regression checks the original span and redaction. |

| A spawned worker could die after Tier 0 and before returning the contextual result. | The worker now publishes Tier 0 evidence over IPC before model inference. A hard process exit test checks that known critical evidence survives retries and DLQ persistence. |
| An early calibration procedure used a fixed threshold grid and returned no positives in the pilot. | The final procedure uses only calibration scores, minimum precision and abstention. Additional development families were authored. Fresh held-out and adversarial families are used for final metrics. |
| The initial integration promoted a deception false positive on the ordinary AI notice. | Contextual findings now route to human review by default. Operators can explicitly opt into promoting high-confidence contextual signals. |
| The initial hybrid benchmark drained only 365.28 turns/s at the 463-turn/s offer. | The profile located duplicate normalization in contextual feature preparation. Inference now reuses Tier 0 normalization, and persistence avoids a second normalization pass. |
| Negating critical precedence failed the dedicated aggregation test. A second mutation initially survived the finding-ID test. | The test previously submitted duplicate terminal writes together, concealing a skipped first write. It now checks the first commit before replay, and then verifies identical IDs after replay. The strengthened test caught the mutant. Both source mutations were restored. |

The instrumented Tier 0 rerun completed three 500-call batches after the timeout change. The opaque original exception remains unconfirmed. The final throughput report retains the peak shortfall.


## Phase 3 review

| Observed issue | Diagnosis and change |
| --- | --- |
| The historical incomplete THREAT audit had only an opaque detector failure code. | The old per-expression wall timer could conflate scheduler delay with regex work. The four exact default expressions have flat alternatives and bounded input. They now use possessive runs without a per-match wall timer. Customized regex still use the deadline. Long near-miss tests compare the old and new spans. The original opaque exception remains unknowable from that record. |
| Several Phase 2 classes had no true positives, and distress had high calibration error on one held-out family. | Added independent development pairs and typed reply/context cues. Froze new test and adversarial families before fitting. On the new common test, the candidate regressed versus Phase 2. It improved the matched adversarial metric. The models remain review aids and their separate confusion matrices are retained. |
| Repeated prepared feature rows were still vectorized on each turn. | Added a bounded process-local keyed fingerprint cache for numeric predictions. The benchmark includes uncached controls and a distinct-utterance arm so the cache benefit is visible without generalizing it to all calls. |
| An interrupted stream could suppress the same reason code for both an inferred missing prerequisite and an explicit trusted denial. | Monitor slots now record the denial provenance and retain the confirmed denial regardless of an interrupted finalization. |
| A write fault after inserting the stream result could otherwise be mistaken for successful finalization. | Result, evidence, and receipt are committed together. The fault-injection test verifies no durable acknowledgement or persisted result and then retries the same finalization. |
| Cloud adapters initially triggered static-checker import failures on the default installation. | Runtime-enable import boundaries keep optional clients out of the default environment. Local service smoke tests verify the actual clients when installed. |
| The first full gate found that three simultaneous audio flags collapsed into one. | The cross-tier evidence key dropped rule and reason for unconfirmed signals. Independent metadata evidence now retains both. The audio regression checks all three flags and confirms that report and logs omit the source text. |
| Browser QA exposed a WebSocket peer-address line from Uvicorn even with access logging disabled. | The CLI suppresses transport-level informational logs. Application lifecycle, audit and review logging retain structured allowlisted fields. |

Browser verification used a local synthetic file upload, redacted evidence highlighting, confirmed review history, the out-of-order live demo, and responsive layouts. Local container smoke checks exercised PostgreSQL migrations and duplicate writes, Redis CAS and TTL, and a Kafka spool reference through durable offset commit.

## Phase 4 validation

| Observed issue | Diagnosis and change |
| --- | --- |
| A custom regex error could discard findings already collected by that rule. | The check previously unwound the full rule. It now keeps matches from earlier turns and completed expressions in the same turn once all exclusions succeed. The check remains incomplete. Concurrent maximum-input and custom-deadline tests preserve known bounds. The historical opaque THREAT exception remains unexplained. |
| When a retry finished successfully, it could lose confirmed evidence produced by the previous failed attempt. | The retry accumulator was applied only to terminal worker failure. It now merges known signals on a successful retry as well. The regression intentionally removes the signal from the second attempt. |
| The paced profile spent most of its CPU time in TF-IDF, including repeated character-window enumeration. | The fast path factors the fitted character analyzer by whitespace token and multiplies sparse count matrices. It uses the same IDF and normalization. Property tests compare its matrix with the reference vectorizer across multilingual inputs. |
| The prior final evaluation used one positive per class. | Frozen paired scenario families increase support. Three candidate configurations were compared on a separate development panel. The selected model's coercion misses and review workload remain visible in the report. |
| The workspace environment could not be resynchronized while the running demo held its executable open. | Verification used isolated virtual environments, preserving the running console and letting runtime and developer dependencies be exercised separately. |
| The first live Kafka offset probe got `NOT_COORDINATOR` during group startup. | The independent smoke observer now retries bounded, known coordinator startup errors. The rerun persisted the valid spool record once and saw the sanitized checksum DLQ before offset 2. |

## Corrective validation

| Observed issue | Diagnosis and change |
| --- | --- |
| All 252 historical evaluation calls received a strong deception signal on the same accurate disclosure. | The contextual engine now bypasses inference only for a closed grammar of whole procedural turns. Tests verify that a suffix restores inference and that missing data, handoff obligations and confirmed critical findings retain their routes. |
| Global retraining improved development coercion recall but introduced misses in unrelated categories. | The selected candidate refits only the coercion head on independent training and calibration families. It retains the feature map and other heads exactly. The choice was frozen before the final holdout was written. |
| Removing procedural alerts exposed two previously masked historical misses after the coercion refit. | One concerned confidentiality conditioned on payment and one claimed approval while dismissing missing documentation. Narrow contextual cues route both kinds of conflict for review even below the model's threshold. The historical failures informed those cues. Independently authored tests check the cues and their benign controls. |
| The Phase 4 peak p99 combined offer latency with Windows subprocess startup. | The corrected benchmark records parsing, durable admission and all worker handshakes before the warm offer clock. The timed path still includes bounded queues, detectors, model inference and SQLite commits. It reports committed throughput and outstanding-event growth. |

## Phase 5

- A finding row was treated as a review task, including already confirmed noncritical violations. Incomplete audits without findings were absent. The queue now separates automatic records from per-call reviewer work and keeps all underlying evidence and individual decisions.
- The corrective holdout had one English deception miss, one Hinglish deception miss and five Hindi misses. Coercion still fired on benign conditions. The new development set showed limited threshold sensitivity and poor calibration in several categories. The existing model and abstention band remain in service.
- Stream finalization previously recalculated projection from raw text without incremental split findings. It now uses the same projections as adjudication, and privacy errors mask the affected text. Cancellation keeps a stream locked until the applying thread exits.
- Valid Kafka messages could move to a dead letter after an audit storage failure. Tests now verify an uncommitted offset during the outage and idempotent handling on restart.
- Fresh-checkout Docker testing exposed MSYS2 rewriting the Linux entrypoint and temporary-directory flags. The Make recipe now preserves container paths on Windows.

## Stabilization

- Duplicate stream finalization returned the historical receipt even when the requested watermark differed. A repeated cancellation could also cancel the task waiting for a thread that still owned mutable stream state. Exact retries remain idempotent, and the stripe now stays held through repeated cancellation.
- Repeated pending jobs could dispatch more than once during a single registration. Admission now retains the duplicate accounting while emitting one pending job. Commit metrics count each durable job once.
- Lower-severity confirmed evidence could absorb higher-severity contextual evidence on the same turn. The evidence merge now retains the separate escalation while continuing to collapse exact duplicates.
- Kafka spool envelopes now reject duplicate keys and invalid checksum shape before file access. Permanent input errors and unavailable storage retain their different acknowledgement paths.
- The historical 1.73 s peak p99 coincided with 1.41 s p99 offer-to-worker wait. Matched 90-second trials with identical synthetic partitions returned 140–185 ms before Phase 5 and 150–165 ms on Phase 5. The recorded spike did not reproduce, and the benchmark provides no basis for a scheduling or durability change. The cause of the individual queue spike remains unverified.
- The Windows timer sometimes woke a producer a few milliseconds before the nominal offer. The benchmark retains nominal offer timestamps across every arm for comparability. This resolution limits precise interpretation of near-zero queue waits.

## Independent pre-submission review

Claude reviewed the implementation against the challenge brief and reproduced each finding before changing code.

- `require_consent_before` compared each charge with the consent cap separately. Ten 5,000-paise charges under a 5,000-paise grant audited CLEAN. The monitor now tracks the cumulative amount drawn per grant; a repeated idempotency key draws once and a fresh grant resets the budget. `tests/test_consent_budget.py` checks batch and streaming and fails on the previous code.
- Every streamed event and stream commit refreshed Prometheus gauges with ledger-wide `SUM`/`GROUP BY` scans. Claude identified the history-dependent cost. Gauges now use indexed pending and dead-letter counts and refresh only in the expiry loop and on scrape. The regression test fails if either live path calls the full ledger counter.
- Receipts counted per-call issue diagnostics as rejected records, so one accepted call with three issues produced `received=4, rejected=3`. Only records that yield no accepted call are counted as rejected; diagnostics are still stored.
- Measured but not changed: the Tier 1 thresholds route almost every synthetic call, including benign long calls, to review (`scripts/review_load.py`). The submission reports this as a limitation instead of retuning thresholds on the evaluation panels.
- `make run` passed `--offline` to uv, so on a machine without a warm package cache it failed before doing anything. CI never noticed because earlier steps had already filled the cache. The flag is gone from `run` and `bench`; `make run` now works from an empty cache.
- The README and parts of SPEC still quoted results from revision `87d4770` (for example 43/46 benign holdout calls routed) next to the current `reports/final/` results (13/46). The documents now cite the current evidence and label the older figures by revision.
- THREAT has no Tier 1 head and only three exact phrase patterns, so "We're going to have you arrested tomorrow" audited `CLEAN` even with the classifiers on. Claude added a narrow `threat_of_force` review cue in `hybrid.py` (engine `hybrid/8`). It only routes to review and never confirms. The threat probe set was written before the cue. The holdout was run once afterwards and stayed identical, as did the development panels and the 144 long benign calls ([evidence](reports/final/threat_cue.json)).
- Claude's first version of that cue flagged "We do not send anyone to your home" as a threat. The negation check only looked at the words before and after the match, but in the "someone will come to your home" pattern the subject, and therefore the "do not", is inside the match. The cue now checks the matched text too, and `tests/test_threat_cue.py` covers the case.

## Reproducibility and regression verification

- An earlier audit version survived the cumulative consent change in the job ID, causing a replay to return a prior CLEAN result. Bumping the engine version now invalidates batch reuse and selects a separate stream receipt namespace. Tests reuse the same ledger and inputs across versions, read the historical records, and confirm idempotency within the newer version.
- Dropping the review ambiguity band looked promising on short development calls. On the longer benign set it removed only one route, and in development it lost three anchored violations, including one injection target. The runtime keeps the frozen settings. The fixed comparison on the held-out panel is documented in [SPEC.md](SPEC.md#tier-1-review-routing-validation).

## Final submission review

- Codex tested an off-path refit of four noisy heads with 16 authored training negatives and 10 separate calibration negatives. It reduced some false alerts but routed 134 of 144 long benign calls and missed extra development targets. The candidate was rejected on development data alone. No candidate weights were written or evaluated on the final holdouts.
- The previous container smoke command exercised the Phase 2 training recipe. The CI smoke now builds and loads the same final recipe as the documented Tier 1 deployment. The runtime image still operates offline as an unprivileged user.
- The container declared console documentation routes but omitted their files from the runtime stage. The review added the four Markdown assets to the image and checked that the existing routes serve them.
