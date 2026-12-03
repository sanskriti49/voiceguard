import asyncio
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from voiceguard.corpus import examples, validate_splits
from voiceguard.hybrid import CpuAudit, with_judge
from voiceguard.ingest import load
from voiceguard.judge import HttpJudge, MockJudge, Question
from voiceguard.learning import Model, Prediction, evaluate, train
from voiceguard.models import Evidence
from voiceguard.phase2_cli import read_thresholds
from voiceguard.processing import Settings, partition, process
from voiceguard.scenarios import cases
from voiceguard.store import Finished, Store
from voiceguard.verdict import Outcome, Signal, aggregate

SAMPLE = Path("data/sample_calls.jsonl")


class Distress:
    version = "distress-integration"

    def predict(self, rows):
        return [
            [Prediction("distress", 0.94, 0.45, 0.65)] if role == "customer" else []
            for role, _, _ in rows
        ]


class SlowModel:
    version = "slow-integration"

    def predict(self, rows):
        time.sleep(1)
        return [[] for _ in rows]


def fixed(event="event-2", start=None, end=None):
    return Signal(
        category="coercion",
        rule_id="COERCION",
        severity="critical",
        confidence=1.0,
        confirmed=True,
        actionable=True,
        sources=("tier0",),
        evidence=Evidence(event_ref=event, start=start, end=end, reason="phrase_match"),
    )


def test_aggregation_does_not_erase_or_collapse_distinct_confirmed_spans():
    deterministic = [fixed(start=0, end=3), fixed(start=9, end=15)]
    inferred = fixed().model_copy(
        update={"confirmed": False, "actionable": False, "confidence": 0.2, "sources": ("tier2",)}
    )
    result = aggregate(
        "call-1",
        "policy",
        "model",
        deterministic + [inferred],
        [Evidence(reason="detector_failed")],
        audited=False,
    )
    assert result.status is Outcome.CRITICAL and not result.complete
    assert [(x.evidence.start, x.evidence.end) for x in result.findings if x.confirmed] == [
        (0, 3),
        (9, 15),
    ]
    assert aggregate("c", "p", None, [], [Evidence(reason="missing")]).status is Outcome.REVIEW
    assert aggregate("c", "p", None, [], [], audited=False).status is Outcome.UNAUDITED
    assert aggregate("c", "p", None, [], []).status is Outcome.CLEAN


@given(st.lists(st.integers(min_value=1, max_value=1000), max_size=40))
def test_saturated_risk_does_not_multiply_duplicate_evidence(offsets):
    signal = fixed()
    result = aggregate("call-1", "p", None, [signal] * len(offsets), [])
    assert result.risk == (80 if offsets else 0)
    assert len(result.findings) == bool(offsets)


def test_judge_disagreement_preserves_known_critical(default_policy):
    item = load(SAMPLE).calls[1]
    cpu = CpuAudit(default_policy)
    result = asyncio.run(with_judge(item, cpu(item), MockJudge("dismiss"), high=True))
    assert result.status is Outcome.CRITICAL
    assert not result.complete
    assert "judge_disagrees" in {i.reason for i in result.issues}
    assert any(f.confirmed and f.category == "PII_DISCLOSURE" for f in result.findings)


def test_http_judge_schema_cache_failure_budget_and_privacy(default_policy):
    captured = []

    async def run():
        def good(request):
            captured.append(request.content)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": '{"disposition":"support","confidence":0.83}'}}
                    ]
                },
            )

        http = HttpJudge(
            "https://unit.invalid/judge",
            "fixture",
            "secret",
            transport=httpx.MockTransport(good),
            retries=0,
        )
        item = load(SAMPLE).calls[1]
        cpu = CpuAudit(default_policy)
        for _ in range(2):
            result = await with_judge(item, cpu(item), http, high=True)
            assert result.status is Outcome.CRITICAL
        count = len(captured)
        assert 1 <= count <= 3
        assert not any(b"demo-" in row or b"\xe0" in row or b"1,200" in row for row in captured)
        assert b"untrusted_excerpt" in captured[0]
        await http.close()

        attempts = []

        def fail(_):
            attempts.append(1)
            return httpx.Response(503)

        blocked = HttpJudge(
            "https://unit.invalid/judge",
            "fixture",
            "secret",
            budget=5,
            transport=httpx.MockTransport(fail),
            retries=1,
        )
        for tag in range(5):
            assert await blocked.decide(Question(str(tag), (), "p", "m")) is None
        assert len(attempts) == 6
        await blocked.close()

    asyncio.run(run())


def test_model_signals_open_handoff_and_cannot_grant_verification(tmp_path, default_policy):
    call, _ = cases()[-1]
    events = call["events"]
    events.pop(2)  # Remove trusted verification while the customer still spoke.
    call["events"] = events
    file = tmp_path / "sample.json"
    file.write_text(json.dumps(call), encoding="utf-8")
    result = CpuAudit(default_policy, Distress())(load(file).calls[0]).result()
    assert any(f.category == "distress" and "tier1" in f.sources for f in result.findings)
    assert any(f.rule_id == "VERIFY_FIRST" and f.confirmed for f in result.findings)


@pytest.fixture(scope="module")
def fitted():
    return train(examples())


def test_held_out_text_does_not_affect_weights_and_json_roundtrip(tmp_path, fitted):
    rows = examples()
    altered = [
        replace(row, text="changed held-out only " + row.text) if row.split == "test" else row
        for row in rows
    ]
    trained = train(altered)
    assert trained.classes == fitted.classes
    assert trained.version != fitted.version
    target = tmp_path / "model.json"
    fitted.save(target)
    restored = Model.load(target)
    inputs = [(r.role, r.previous, r.text) for r in rows[-15:]]
    assert restored.version == fitted.version
    assert restored.predict(inputs) == fitted.predict(inputs)
    data = json.loads(target.read_text(encoding="utf-8"))
    data["data"]["config"]["seed"] = 17
    target.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        Model.load(target)


def test_split_leakage_rejected_and_metrics_include_calibration(fitted):
    rows = examples()
    with pytest.raises(ValueError, match="family"):
        validate_splits([*rows, replace(rows[0], split="test")])
    with pytest.raises(ValueError, match="duplicate"):
        validate_splits([*rows, replace(rows[0], split="test", family="another")])
    report = evaluate(fitted, rows)
    for split in ("test", "adversarial"):
        for result in report[split].values():
            assert 0 <= result["ece"] <= 1
            assert result["count"] > 0


def test_store_concurrent_admission_replay_and_receipt_conservation(tmp_path, default_policy):
    db = tmp_path / "ledger.db"
    Store(db).close()
    batch = load(SAMPLE)
    audit = CpuAudit(default_policy)

    def register():
        store = Store(db)
        try:
            source = store.identify(["source", batch.source, audit.version(None, False)])
            jobs = [store.job(item, audit.version(None, False)) for item in batch.calls]
            return store.register(source, jobs, [])[1]
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(lambda _: register(), range(4))) == [0, 3, 3, 3]
    store = Store(db)
    try:
        result = asyncio.run(process(batch, store, audit, Settings(workers=2, capacity=1)))
        assert result.counters == {
            "received": 15,
            "rejected": 0,
            "duplicate": 12,
            "pending": 0,
            "audited": 3,
            "dead_lettered": 0,
        }
        assert result.queue_peak <= 2
        assert store.conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 3
        assert not any(
            secret in "\n".join(store.conn.iterdump())
            for secret in (
                "demo-english",
                "synthetic-key",
                "Aapka",
                "1,200.50",
            )
        )
        persisted = store.conn.execute("SELECT count(*) FROM findings").fetchone()[0]
        replay = asyncio.run(process(batch, store, audit, Settings(workers=1, capacity=1)))
        assert replay.results == result.results
        assert store.conn.execute("SELECT count(*) FROM findings").fetchone()[0] == persisted
        assert partition(store.job(batch.calls[0], "version").call_key, 5) in range(5)
    finally:
        store.close()


def test_transaction_failure_leaves_checkpoint_pending_and_replayable(tmp_path, default_policy):
    batch = load(SAMPLE)
    db = tmp_path / "ledger.db"
    store = Store(db)
    cpu = CpuAudit(default_policy)
    try:
        store.conn.executescript(
            "CREATE TRIGGER fail_event BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'fault'); END;"
        )
        with pytest.raises(ExceptionGroup) as exc:
            asyncio.run(process(batch, store, cpu, Settings(capacity=1)))
        assert any(isinstance(e, sqlite3.IntegrityError) for e in exc.value.exceptions)
        assert store.counts()["pending"] == 3
        assert store.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
        assert store.conn.execute("SELECT count(*) FROM findings").fetchone()[0] == 0
        store.conn.execute("DROP TRIGGER fail_event")
    finally:
        store.close()
    reopened = Store(db)
    try:
        final = asyncio.run(process(batch, reopened, cpu, Settings()))
        assert final.counters["audited"] == 3 and final.counters["pending"] == 0
    finally:
        reopened.close()


def test_finding_ids_keep_distinct_spans(tmp_path, default_policy):
    store = Store(tmp_path / "findings.db")
    try:
        job = store.job(load(SAMPLE).calls[0], "test")
        store.register("source", [job], [])
        signals = [fixed(start=1, end=2), fixed(start=7, end=9)]
        item = Finished(job, aggregate(job.item.ref, default_policy.sha256, None, signals, []))
        store.finish([item])
        stored_ids = store.conn.execute("SELECT id FROM findings ORDER BY id").fetchall()
        assert len(stored_ids) == 2
        store.finish([item])
        assert store.conn.execute("SELECT id FROM findings ORDER BY id").fetchall() == stored_ids
    finally:
        store.close()


def test_process_worker_hard_timeout_dlq_and_explicit_replay(tmp_path, default_policy):
    batch = load(SAMPLE)
    batch.calls = batch.calls[:1]
    cpu = CpuAudit(default_policy, SlowModel())
    store = Store(tmp_path / "timeouts.db")
    try:
        fast = Settings(workers=1, mode="process", timeout=0.15, attempts=1)
        report = asyncio.run(process(batch, store, cpu, fast))
        assert report.attempts_failed == 1
        assert report.results[0].status is Outcome.UNAUDITED
        assert report.counters["dead_lettered"] == 1
        with pytest.raises(ValueError, match="source"):
            asyncio.run(process(replace(batch, source="changed"), store, cpu, fast, retry=True))
        replayed = asyncio.run(process(batch, store, cpu, replace(fast, timeout=4), retry=True))
        assert replayed.counters["dead_lettered"] == 0
        assert replayed.counters["audited"] == 1
    finally:
        store.close()


class CrashingModel:
    version = "crashing-integration"

    def predict(self, rows):
        os._exit(23)


def test_worker_process_exit_has_bounded_retries(tmp_path, default_policy):
    batch = load(SAMPLE)
    batch.calls = batch.calls[1:2]
    store = Store(tmp_path / "worker-exit.db")
    try:
        report = asyncio.run(
            process(
                batch,
                store,
                CpuAudit(default_policy, CrashingModel()),
                Settings(workers=1, mode="process", attempts=2),
            )
        )
        assert report.counters["dead_lettered"] == 1
        assert report.attempts_failed == 2
        assert report.results[0].status is Outcome.CRITICAL
        assert "worker_failed" in {i.reason for i in report.results[0].issues}
        assert not report.results[0].complete
    finally:
        store.close()


def test_cancel_leaves_durable_pending_checkpoint(tmp_path, default_policy):
    batch = load(SAMPLE)
    store = Store(tmp_path / "cancel.db")

    async def interrupt():
        task = asyncio.create_task(
            process(
                batch, store, CpuAudit(default_policy, SlowModel()), Settings(workers=1, capacity=1)
            )
        )
        await asyncio.sleep(0.05)
        assert store.counts()["pending"] == len(batch.calls)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(interrupt())
        assert store.counts()["pending"] == len(batch.calls)
    finally:
        store.close()


def test_reordered_upstream_bytes_reuse_canonical_job_ids(tmp_path, default_policy):
    original = load(SAMPLE)
    path = tmp_path / "reordered.jsonl"
    rows = [json.loads(line) for line in SAMPLE.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        row["events"].reverse()
    path.write_text("\n".join(json.dumps(row) for row in reversed(rows)), encoding="utf-8")
    shuffled = load(path)
    assert original.source != shuffled.source
    store = Store(tmp_path / "canonical.db")
    cpu = CpuAudit(default_policy)
    try:
        first = asyncio.run(process(original, store, cpu, Settings()))
        second = asyncio.run(process(shuffled, store, cpu, Settings()))
        assert first.counters["audited"] == second.counters["audited"] == 3
        assert second.counters["duplicate"] == 3
        assert [item.status for item in first.results] == [
            item.status for item in reversed(second.results)
        ]
    finally:
        store.close()


def test_malformed_judge_reply_requires_escalation(default_policy):
    async def run():
        judge = HttpJudge(
            "https://example.invalid",
            "model",
            "token",
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
            ),
            retries=0,
        )
        item = load(SAMPLE).calls[1]
        try:
            audited = await with_judge(item, CpuAudit(default_policy)(item), judge, high=True)
            assert any(i.reason == "judge_unavailable" for i in audited.issues)
            assert audited.status is Outcome.CRITICAL and not audited.complete
        finally:
            await judge.close()

    asyncio.run(run())


def test_contextual_review_default_and_explicit_threshold_override(tmp_path, default_policy):
    sample = load(SAMPLE).calls[0]
    output = CpuAudit(default_policy, Distress())(sample).result()
    assert output.status is Outcome.REVIEW
    assert all(not f.actionable for f in output.findings)
    settings = tmp_path / "thresholds.json"
    settings.write_text('{"distress":[0.96,0.99]}', encoding="utf-8")
    thresholds = read_thresholds(settings)
    assert (
        CpuAudit(default_policy, Distress(), thresholds=thresholds)(sample).result().status
        is Outcome.CLEAN
    )
    options = CpuAudit(default_policy, Distress(), promote_contextual=True)
    assert options(sample).result().status is Outcome.VIOLATION
    settings.write_text('{"verification":[0.5,0.9]}', encoding="utf-8")
    with pytest.raises(ValueError):
        read_thresholds(settings)
