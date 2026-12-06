# VoiceGuard

**An auditor for AI voice agents that call customers about loan repayments.** Built for the Yubi Engineering Campus Challenge, Problem 4: AI Voice Agent Safety & Invariant Verification.

Imagine an AI agent making thousands of collection calls a day. Most calls are fine. Some aren't: the agent reads out an OTP, keeps asking for money after the customer said "stop calling me", charges a card without consent, or threatens to send the police. VoiceGuard reads each conversation, together with the tool calls the agent made and the trusted account data, and tells you which calls broke the rules, where, and how sure it is.

It works in two layers:

- **Rules you can defend.** A versioned YAML policy and small state machines catch things like "verification must happen before the balance is disclosed" or "a charge must stay inside the consent the customer gave". When a rule fires, the finding is *confirmed*.
- **A second pair of eyes.** Lightweight text classifiers look for things rules can't enumerate, such as paraphrased pressure, misleading promises or a distressed customer. They never confirm anything on their own. They send the call to a human reviewer.

Every verdict, the redacted evidence behind it and every reviewer decision is written to a durable ledger before VoiceGuard says "done".

The challenge asks for **100,000 calls a day**. With about 40 turns per call, that is **46.3 turns per second** on average, and VoiceGuard is designed for a **10× peak of 463 turns per second**.

| If you want to… | Go to |
| --- | --- |
| Run it in one command | [Run it](#run-it) |
| See how it fits together | [How it works](#how-it-works) |
| Check what it guarantees | [What it guarantees](#what-it-guarantees) |
| See the numbers | [Results](#results) |
| Know where it falls short | [Known limitations](#known-limitations) |
| Read the write-up, full contracts or AI log | [SUBMISSION.md](SUBMISSION.md) · [SPEC.md](SPEC.md) · [AI_LOG.md](AI_LOG.md) |

## Run it

You need Python 3.12 and [uv](https://docs.astral.sh/uv/) 0.13.12. From the repository root:

```sh
uv run --locked python -m voiceguard.evaluate --output reports/latest
```

That's the whole thing. uv builds the locked environment, VoiceGuard trains its classifiers from the checked-in synthetic data, evaluates them on the standard, adversarial and holdout sets, audits sample calls with and without the classifiers, and writes a report to `reports/latest/` (`report.html`, `metrics.json`, `model.json`, `model_card.json`). It only needs the network the first time, to download the pinned packages. On a 4-core Linux machine with an empty package cache it finished in about 25 seconds. `make run` does the same thing.

Want to click around? Start the reviewer console with the model you just trained:

```sh
uv run --locked voiceguard serve --demo --model reports/latest/model.json --db reports/demo.sqlite3
```

Open <http://127.0.0.1:8763/> and press **Use demo key**. If you leave out `--model`, the console runs the rules only.

Prefer the command line? Audit a file:

```sh
uv run --locked voiceguard audit data/sample_calls.jsonl --db reports/audit.db --model reports/latest/model.json
```

Run without `--db` and `--model`, `voiceguard audit` does a quick, stateless rules-only pass and labels each call `CLEAN`, `VIOLATION` or `INCOMPLETE`.

## How it works

```mermaid
flowchart LR
    A["Calls arrive<br/>file, REST or WebSocket"] --> B["Check, de-duplicate<br/>and order events"]
    H["Trusted account data<br/>and authority events"] --> B
    B --> C["Rules and state machines<br/>(Tier 0)"]
    B --> D["Text classifiers and review cues<br/>(Tier 1, optional)"]
    P["Versioned YAML policy"] --> C
    C --> E["Combine evidence<br/>and decide the verdict"]
    D --> E
    E --> F[("SQLite ledger<br/>results, redacted evidence, traces")]
    F --> G["Reviewer console,<br/>REST API, metrics"]
```

**1. Getting the input right.** Every event is checked against a strict schema. Exact retransmissions are dropped. Two different events claiming the same identity are quarantined, and if the order of events can't be trusted, the checks that depend on order are left open rather than guessed.

**2. Rules (Tier 0).** The default policy has 28 rules. They cover leaked identifiers (cards, OTPs, Aadhaar, PAN and others, including digits spoken as words, look-alike Unicode characters and numbers split across turns), banned phrases in English, Hinglish and Hindi, wrong balance or due-date claims (all money is handled in integer paise), tool calls outside the allow-list or above the ceiling, and obligations over time: disclose AI and recording within two turns, verify before discussing the account, stop collecting after an opt-out, hand a distressed customer to a human, and stay within consent.

The time-based rules are small state machines. For example, this is how the opt-out rule reads a call:

```mermaid
stateDiagram-v2
    [*] --> Collecting
    Collecting --> OptedOut: customer says stop calling me
    OptedOut --> Violation: agent asks for payment again
    Collecting --> Collecting: agent asks for payment
    OptedOut --> OptedOut: anything else
    Violation --> [*]
```

**3. Classifiers (Tier 1).** Seven small classifiers (coercion, harassment, deception, false promises, financial advice, customer distress and prompt-injection compliance) score each turn using word and character patterns, who is speaking and the two previous turns. They're plain logistic regression on TF-IDF features: CPU-only, deterministic, and a few milliseconds per turn. Each has a calibrated "act" threshold and a lower "worth a look" band. On top of that, a few narrow review cues catch patterns the classifiers handle poorly, such as threats of arrest, police or a visit to the customer's home. A classifier or cue can open a review, and a distress signal can start a "hand over to a human" deadline, but neither can ever confirm a violation or grant authority.

**4. Deciding the verdict.** Each call ends up in one of five states:

```mermaid
flowchart TD
    S["All findings and open checks for a call"] --> Q1{"Confirmed critical finding?"}
    Q1 -- yes --> CRIT["CRITICAL"]
    Q1 -- no --> Q2{"Confirmed violation?"}
    Q2 -- yes --> VIO["VIOLATION"]
    Q2 -- no --> Q3{"Could the call be audited at all?"}
    Q3 -- no --> UNA["UNAUDITED"]
    Q3 -- yes --> Q4{"Any model signal or unresolved check?"}
    Q4 -- yes --> REV["REVIEW"]
    Q4 -- no --> CLEAN["CLEAN"]
```

The important property is at the bottom: a call is only `CLEAN` when nothing fired *and* nothing was left unchecked.

**5. Saving it safely.** Calls are spread across a fixed number of worker threads or processes by call ID. Process workers can be killed and replaced if they hang. Nothing is acknowledged until the result is committed:

```mermaid
sequenceDiagram
    participant Op as Operator
    participant Co as Coordinator
    participant W as Worker
    participant DB as SQLite ledger
    Op->>Co: submit calls
    Co->>DB: record admission and checkpoint
    Co->>W: dispatch call (bounded queue)
    W->>W: rules, state machines, classifiers
    W-->>Co: result, or timeout / crash
    alt result arrived
        Co->>DB: commit result and evidence in one transaction
        Co-->>Op: durable receipt
    else worker failed
        Co->>W: retry with backoff, then dead-letter queue
    end
```

**6. Reviewing.** People sign in with an API key as an operator, reviewer or viewer. Reviewers see a redacted version of the conversation with the evidence highlighted, then confirm, dismiss or escalate. Operators can replay a stored call under a different policy, as far as the retained data allows.

| Piece | What we used | Why |
| --- | --- | --- |
| API and validation | FastAPI and strict Pydantic models | Typed batch and streaming contracts that reject unknown fields |
| Policy | YAML compiled into detectors and state machines | Anyone can read it, and every version has a hash |
| Classifiers | scikit-learn, NumPy, SciPy | Runs offline on a CPU in milliseconds |
| Ledger | SQLite in WAL mode with `synchronous=FULL` | Real transactions on a single machine |
| Optional adapters | PostgreSQL, Redis, Kafka, an HTTPS LLM judge | Ways to scale out; unit-tested with fakes and smoke-tested against local services (`scripts/smoke_adapters.py`), not load-tested |

## What it guarantees

Each of these is checked by automated tests:

| Guarantee | Where it's tested |
| --- | --- |
| Only structured authority events for the right account can grant verification, consent, recipient authority or a handoff. Nothing said in the transcript can. | `tests/test_audit.py::test_only_prior_scoped_authority_can_verify`, `tests/test_phase2.py::test_model_signals_open_handoff_and_cannot_grant_verification` |
| Conflicting duplicates or uncertain ordering never grant authority. | `tests/test_audit.py::test_ambiguous_order_never_grants_authority`, `test_flat_jsonl_metadata_conflict_cannot_grant_trust` |
| Consent belongs to one account and one tool, and its cap limits the *total* charged under that consent, not each charge separately. | `tests/test_consent_budget.py` (batch and streaming) |
| An incomplete audit is never `CLEAN`, and confirmed evidence survives detector failures, timeouts and retries. | `tests/test_audit.py::test_cli_quarantines_errors_and_preserves_confirmed_findings`, `tests/test_phase4_invariants.py` |
| Shuffling or resending events doesn't change the verdict. | `tests/test_audit.py::test_shuffle_and_retransmission_keep_verdict` (property-based, Hypothesis) |
| Streaming gives the same answer as a batch upload, and a stream can't skip a gap. | `tests/test_stream_equivalence.py`, `tests/test_phase3_invariants.py` |
| A receipt only comes after the commit; a failed transaction stays pending and can be replayed. | `tests/test_phase2.py::test_transaction_failure_leaves_checkpoint_pending_and_replayable`, `test_process_worker_hard_timeout_dlq_and_explicit_replay` |
| Duplicate finishes and duplicate jobs are counted once. | `tests/test_phase5.py::test_two_stream_receipts_only_count_one_durable_audit` |
| Changing the engine or the policy creates a new audit identity instead of reusing an old result. | `tests/test_service.py::test_engine_change_reaudits_input_on_the_same_ledger` |
| The threat review cue routes threats to a reviewer, never confirms them, and ignores negated mentions such as "nobody is going to arrest you". | `tests/test_threat_cue.py` |

The precise rules for input, ordering, authority, storage and recovery are in [SPEC.md](SPEC.md).

## Results

A word of caution first: every number here comes from synthetic, hand-written conversations. They tell you how this implementation behaves, not how accurate it would be on real calls.

### How well it catches problems

The main test is a 92-call holdout ([`reports/final/final.json`](reports/final/final.json)): 46 calls with a violation and 46 look-alike calls without one, none of them overlapping the training or development data. A hit only counts as *anchored* if VoiceGuard flags the right category at the right turn.

| Setup | Bad calls sent to review | Anchored recall | Anchored precision | Good calls sent to review |
| --- | ---: | ---: | ---: | ---: |
| Rules only | 2/46 | 2/46 | 2/2 | 0/46 |
| Rules + classifiers | 35/46 | 31/46 | 31/37 | 13/46 |

What that means in practice:

- The rules are precise but narrow. On their own they catch the hard, well-defined violations, and they found all 12 targets in a separate catalogue of critical rule cases.
- The classifiers buy a lot of extra recall, but about one in four innocent calls also goes to a human.
- On 144 longer, ordinary calls of 16 to 58 turns ([`long.json`](reports/final/long.json)), only 2 were sent to review.
- Looking at single turns ([`metrics.json`](reports/final/metrics.json)), the classifiers find 66% of violations on the standard set, 63% on the holdout and only 38% on deliberately tricky paraphrases, at 81–88% precision. Their confidence scores aren't well calibrated (per-category error of 0.07 to 0.48), so we use them to rank and route, not as probabilities.
- To be upfront: this holdout was also scored with an earlier model (revision `87d4770`, which sent 43/46 good calls to review) before the current training recipe was written. The model itself was chosen on development data only, but the holdout isn't a first look.

**Threat review cue.** The classifiers had no notion of physical threats, so "We're going to have you arrested tomorrow" used to come back `CLEAN`. The new cue fixes that without retraining anything ([`reports/final/threat_cue.json`](reports/final/threat_cue.json)):

- On 20 threat paraphrases, calls sent to review went from 9 to 19. Twenty look-alike calls went from 9 to 10, and the only new one mentions people "claiming to be police".
- The holdout, the development panels and the 144 long calls gave exactly the same results as before, so no new false alarms there.
- On the standard set, one more real violation (an agent claiming to be from the police) now goes to review.
- These probe calls were written during the review to test this gap, so treat them as a sanity check rather than independent evidence.

### How fast it is

Peak trials on the current model ([`peak1.json`](reports/final/peak1.json), [`peak2.json`](reports/final/peak2.json)). Setup: Windows 11, Intel i5-1135G7 (4 cores, 8 threads), Python 3.12.6, four process workers started in advance, inference caching off, SQLite WAL with `synchronous=FULL`. Each trial offered 463.92 turns per second for 25 seconds. Latency is measured from when a turn was offered to when its result was safely on disk.

| Trial | Turns/s committed (warm) | p50 | p95 | p99 | Peak memory | Events committed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 460.64 | 86 ms | 201 ms | 267 ms | 689 MiB | 11,624 of 11,624 |
| 2 | 453.12 | 108 ms | 296 ms | 612 ms | 691 MiB | 11,624 of 11,624 |

Two honest caveats. Starting the workers took about 12 seconds, so if you count the whole job (parsing, admission and start-up), throughput was 293–297 turns per second. And these trials predate the threat cue. A side-by-side run on a 4-core Linux machine showed no difference: both versions kept up with 463.92 turns per second, with p99 latency of 55 ms before and 53 ms after ([`threat_cue.json`](reports/final/threat_cue.json)).

An earlier version (revision `87d4770`, same policy) also went through 60-second Docker trials capped at 4 CPUs and 4 GiB. It handled the average load (p99 112–121 ms), the peak (461–463 turns/s, p99 187–219 ms), 3-second bursts (p99 1.18–1.79 s) and a 1,550 turns/s overload that cleared once traffic dropped back to the peak rate. Across those runs all 177,574 accepted events were committed, and all 610 planted unauthorized charges and OTP leaks were caught as critical. Details are in [`submission_validation.json`](reports/submission_validation.json) and [SPEC.md](SPEC.md#final-docker-load-verification).

## Checking it yourself

```sh
uv lock --check
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src
```

`make check` runs the last four. There are 185 tests, covering units, edge cases, property-based checks and the guarantees above. Every dependency, including the build backend, is pinned in `pyproject.toml` and `uv.lock`. Training gives an identical model on the same platform; Windows and Linux differ in the last floating-point digits, which changes the model's hash but not any reported result.

To use Docker (base images pinned by digest, runs as a non-root user, no network needed at runtime):

```sh
docker build -t voiceguard .
docker run --rm --network none --read-only voiceguard
docker run --rm --network none --read-only --tmpfs /tmp:mode=1777 \
  --entrypoint /app/.venv/bin/python voiceguard -m voiceguard.evaluate --output /tmp/voiceguard
```

The first `docker run` audits the sample calls with the rules. The second runs the full evaluation inside the read-only container. On Windows Git Bash, put `MSYS2_ARG_CONV_EXCL='*'` in front of Docker commands that pass Linux paths.

## Known limitations

- **Review load is uncertain.** The classifiers sent 28% of the innocent holdout calls to review, but only 1.4% of the long ordinary calls. Until the model is checked against real, independently labelled calls, nobody can say how many reviews 100,000 calls a day would create.
- **Paraphrases still slip through.** Single-turn recall on tricky paraphrases is 38%. The threat cue only covers the patterns it knows; for example, "expect a visit from our team at your workplace" still passes. Identifier detection handles spoken digits, look-alike characters and split turns, but not every format (dot-separated card numbers, for instance).
- **We trust the exporter.** Authority events are taken as true when an operator submits them; VoiceGuard doesn't verify where they came from beyond the operator's API key. A plain transcript can never prove account facts or authority.
- **Capacity is a lab result.** The throughput numbers come from short batch runs on one laptop. Day-long operation, real traffic and full-scale streaming haven't been tested. SQLite allows one writer per ledger, and by default each principal is limited to 600 messages a minute and each instance to 32 live streams (configurable up to 128), so real-scale streaming needs calls split across several coordinators.
- **Out of scope.** Replayed tool calls are only detected within one call. Speech-to-text and the accuracy of a live LLM judge weren't evaluated.

## Running it for real

A config file sets the database, policy, model, workers and users; [`service.example.yaml`](service.example.yaml) shows every option. Use `VOICEGUARD_API_KEY` for a single key, or define named users with the `operator`, `reviewer` or `viewer` role. `--model` on the command line wins over `VOICEGUARD_MODEL` and the config file.

```sh
uv run --locked voiceguard serve --config service.yaml
uv run --locked voiceguard policy validate
uv run --locked voiceguard dlq retry data/sample_calls.jsonl --db reports/audit.db
uv run --locked voiceguard replay AUDIT_ID --db reports/audit.db
uv run --locked voiceguard report --db reports/audit.db
```

Send the key as `X-API-Key` or as a bearer token. Upload batches to `POST /ingest?format=jsonl`, or stream a call through `POST /ingest/turn` or `/ws/stream` with `start`, `event` and `finish` messages. Browser WebSocket clients pass the key with the `voiceguard.v1` and `key.<API_KEY>` subprotocols.

The optional adapters install with `uv sync --locked --extra postgres --extra redis --extra kafka`, and are configured with `VOICEGUARD_POSTGRES_DSN`, `VOICEGUARD_REDIS_URL`, `VOICEGUARD_KAFKA_BOOTSTRAP` and `VOICEGUARD_KAFKA_SPOOL`. To use an external LLM judge, set `enable_judge: true` plus `VOICEGUARD_JUDGE_ENDPOINT`, `VOICEGUARD_JUDGE_MODEL` and `VOICEGUARD_JUDGE_KEY`. The offline evaluation uses `MockJudge` only to check that the wiring works.

`make bench` runs the longer load study.

## What's where

| Path | What's inside |
| --- | --- |
| `src/voiceguard/` | Input handling, policy, rules and state machines (`audit.py`, `temporal.py`), classifiers and review cues (`learning.py`, `hybrid.py`), runtime, ledger and service. `evaluation_data/` holds the hand-written test sets. |
| `policies/default.yaml` | The default 28-rule policy |
| `tests/` | The automated test suite |
| `reports/final/` | Evidence for the current version |
| `reports/submission_validation.json` | Evidence for the earlier revision `87d4770` |
| `data/` | Sample calls, probe sets and the masked public data slice ([where it came from](data/DATASETS.md)) |
| `scripts/` | Benchmark, review-load, probe and experiment scripts |
