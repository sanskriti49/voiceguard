# AI assistance log

Codex (GPT-6) assisted with implementation, test authoring, debugging and documentation. The regression tests use scenario inputs with explicit expected outcomes.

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
