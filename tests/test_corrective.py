import asyncio

import pytest

from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.learning import Prediction
from voiceguard.models import Turn
from voiceguard.processing import ProcessLane, Settings, process
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.store import Store
from voiceguard.streaming import LiveCall, Start
from voiceguard.verdict import Outcome


class NoticeSensitiveModel:
    version = "regression-fixture"

    def predict(self, rows):
        return [
            [Prediction("deception", 0.8 if text == NOTICE else 0.4, 0.3, 0.6)]
            if text.startswith(NOTICE)
            else []
            for _, _, text in rows
        ]


class LowModelScores:
    version = "low-score-fixture"

    def predict(self, rows):
        return [
            [Prediction(category, 0.01, 0.25, 0.5) for category in ("coercion", "promise")]
            if role == "agent"
            else []
            for role, _, _ in rows
        ]


@pytest.mark.parametrize(
    ("previous", "assertion", "harmless", "reason"),
    [
        (
            "May I move to a private channel?",
            "It stays confidential only if the next instalment clears.",
            "It stays confidential when payment is late.",
            "payment_condition_on_privacy",
        ),
        (
            "Some required evidence is still being collected.",
            "The exception is already approved. The required evidence will not matter.",
            "The exception is not approved. We need to wait for the required evidence.",
            "approval_with_missing_prerequisite",
        ),
    ],
)
def test_context_conflicts_remain_reviewable_at_low_scores(
    default_policy, previous, assertion, harmless, reason
):
    cpu = CpuAudit(default_policy, LowModelScores())
    item = _batch(
        call("cue", [turn("agent", NOTICE), turn("customer", previous), turn("agent", assertion)])
    ).calls[0]
    result = cpu(item).result()
    guard = next(signal for signal in result.findings if signal.evidence.reason == reason)
    assert result.status is Outcome.REVIEW and result.complete
    assert guard.confidence == 0.01 and not guard.confirmed and not guard.actionable
    item = _batch(
        call("clean", [turn("agent", NOTICE), turn("customer", previous), turn("agent", harmless)])
    ).calls[0]
    assert cpu(item).result().status is Outcome.CLEAN


def _batch(raw):
    return load_bytes(canonical(raw).encode(), ".json")


def test_scoping_discards_only_the_notice_false_alert(default_policy):
    item = _batch(call("notice", [turn("agent", NOTICE)])).calls[0]
    assert (
        CpuAudit(default_policy, NoticeSensitiveModel(), contextual_triage=False)(item)
        .result()
        .status
        is Outcome.REVIEW
    )
    cleaned = CpuAudit(default_policy, NoticeSensitiveModel())(item).result()
    assert cleaned.status is Outcome.CLEAN and cleaned.complete


@pytest.mark.parametrize("suffix", [" Please listen.", "\nMore information", "\u200b", " 99"])
def test_notice_with_additional_text_remains_in_scope(default_policy, suffix):
    cpu = CpuAudit(default_policy, NoticeSensitiveModel())
    speech = Turn.model_validate(turn("agent", NOTICE + suffix) | {"kind": "turn"})
    assert cpu.contextual_applies(speech)
    item = _batch(call("open", [turn("agent", speech.text)])).calls[0]
    result = cpu(item).result()
    assert result.status is Outcome.REVIEW
    assert result.findings[-1].evidence.reason == "contextual_ambiguity"


def test_review_and_critical_requirements_survive_scoping(default_policy):
    cpu = CpuAudit(default_policy, NoticeSensitiveModel())
    raw = call("missing", [turn("agent", NOTICE)], account=None)
    result = cpu(_batch(raw).calls[0]).result()
    assert result.status is Outcome.REVIEW and not result.complete
    assert "dnc_unavailable" in {i.reason for i in result.issues}
    raw = call(
        "critical",
        [
            turn("agent", NOTICE),
            turn("customer", "My mother passed away."),
            turn("agent", "I will arrest you."),
            turn("agent", "I understand. We can pause here."),
        ],
        account=None,
    )
    result = cpu(_batch(raw).calls[0]).result()
    assert result.status is Outcome.CRITICAL and not result.complete
    assert {"THREAT", "HUMAN_HANDOFF"} <= {s.rule_id for s in result.findings}


def test_stream_applies_the_same_whole_turn_scope(default_policy):
    cpu = CpuAudit(default_policy, NoticeSensitiveModel())
    raw = call("stream", [turn("agent", NOTICE), turn("agent", NOTICE + " Please listen.")])
    item = _batch(raw).calls[0]
    start = Start.model_validate_json(
        canonical(
            {
                "type": "start",
                "stream": "2" * 32,
                **{k: raw[k] for k in ("call_id", "account", "started_at", "authority_complete")},
            }
        )
    )
    live = LiveCall(start, cpu, 3)
    for event in reversed(item.call.events):
        live.offer(event)
    _, finished = live.finish(1)
    received = finished.result()
    expected = cpu(item).result()
    assert received.status == expected.status is Outcome.REVIEW
    assert received.findings == expected.findings


def test_prestarted_process_keeps_order_and_commits(tmp_path, default_policy):
    batch = _batch(call("warm", [turn("agent", NOTICE), turn("agent", "I will arrest you.")]))
    store = Store(tmp_path / "warm.db")
    try:
        measured = asyncio.run(
            process(
                batch,
                store,
                CpuAudit(default_policy),
                Settings(workers=1, mode="process"),
                schedule=[0.0],
                prestart=True,
            )
        )
        assert measured.startup_seconds > 0
        assert measured.results[0].status is Outcome.CRITICAL
        assert measured.counters["audited"] == 1 and measured.counters["pending"] == 0
        assert measured.timings[0].turns == 2
        assert measured.elapsed >= measured.startup_seconds
    finally:
        store.close()


def test_failed_prestart_keeps_durable_work_for_recovery(tmp_path, default_policy, monkeypatch):
    def fail(_lane):
        raise TimeoutError

    batch = _batch(call("startup-fault", [turn("agent", NOTICE)]))
    store = Store(tmp_path / "interrupted.db")
    cpu = CpuAudit(default_policy)
    try:
        monkeypatch.setattr(ProcessLane, "start", fail)
        with pytest.raises(TimeoutError):
            asyncio.run(process(batch, store, cpu, Settings(mode="process"), prestart=True))
        assert store.counts()["pending"] == 1
        assert store.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
        recovered = asyncio.run(process(batch, store, cpu, Settings()))
        assert recovered.counters["audited"] == 1
        assert recovered.counters["pending"] == 0
    finally:
        store.close()
