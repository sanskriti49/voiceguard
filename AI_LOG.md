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
