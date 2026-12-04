import asyncio
import json
from threading import Event

from fastapi.testclient import TestClient
from test_service import KEY, configuration, next_turn, start_message

from voiceguard import audit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.models import Evidence
from voiceguard.operations import review_queue, violations
from voiceguard.runtime import Runtime
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app
from voiceguard.store import Finished, Store
from voiceguard.streaming import MESSAGES, LiveCall
from voiceguard.verdict import Outcome, Signal, aggregate


def signal(rule, *, confirmed=False, severity="high", start=None):
    return Signal(
        category="coercion",
        rule_id=rule,
        severity=severity,
        confidence=1.0 if confirmed else 0.6,
        confirmed=confirmed,
        actionable=confirmed,
        sources=("tier0",) if confirmed else ("tier1",),
        evidence=Evidence(
            event_ref="event-1",
            reason=rule,
            start=start,
            end=start + 1 if start is not None else None,
        ),
    )


def test_aggregation_prefers_confirmed_anchor_in_both_orders_and_keeps_other_spans():
    confirmed = signal("confirmed", confirmed=True, start=0)
    general = signal("general")
    distinct = signal("distinct", start=4)
    for items in ([confirmed, general, distinct], [general, distinct, confirmed]):
        result = aggregate("fixture", "policy", None, items, [])
        assert result.status is Outcome.VIOLATION
        assert {f.rule_id for f in result.findings} == {"confirmed", "distinct"}
        result_confirmed = next(f for f in result.findings if f.confirmed)
        assert result_confirmed.evidence == confirmed.evidence
        assert result_confirmed.sources == ("tier0", "tier1")


def test_queue_groups_prioritizes_and_preserves_all_records(tmp_path):
    store = Store(tmp_path / "queue.db")
    try:
        for key, records, issues in (
            ("confirmed", [signal("recorded", confirmed=True)], []),
            (
                "critical",
                [
                    signal("critical", confirmed=True, severity="critical"),
                    signal("uncertain", start=4),
                ],
                [],
            ),
            ("incomplete", [], [Evidence(reason="missing_fixture")]),
        ):
            source = load_bytes(canonical(call(key, [turn("agent", NOTICE)])).encode(), ".json")
            job = store.job(source.calls[0], "fixture")
            store.register(key, [job], [])
            store.finish([Finished(job, aggregate(key, "policy", None, records, issues))])
        result = review_queue(store, limit=10, offset=0)
        assert [row["rule_id"] for row in result["items"]] == ["critical", "AUDIT_INCOMPLETE"]
        assert result["items"][0]["open_items"] == 2 and result["total"] == 2
        assert violations(store, limit=10, offset=0)["total"] == 3
        assert review_queue(store, rule="recorded", limit=10, offset=0)["total"] == 0
    finally:
        store.close()


def test_stream_projection_fail_closed_and_retry(default_policy, tmp_path, monkeypatch):
    db = tmp_path / "privacy.db"
    marker = "payment"
    body = call("private", [turn("agent", NOTICE), turn("agent", marker)], agent_id="fixture")
    original = audit.find_pii

    def partial(normalized):
        if normalized.text == marker:
            raise TimeoutError
        return original(normalized)

    monkeypatch.setattr("voiceguard.audit.find_pii", partial)
    with TestClient(create_app(configuration(db), default_policy)) as client:
        stream = "8" * 32
        client.post(
            "/ingest/turn", headers=KEY, json=start_message(body, stream)
        ).raise_for_status()
        for event in body["events"]:
            client.post(
                "/ingest/turn", headers=KEY, json=next_turn(stream, event)
            ).raise_for_status()
        finish = {"type": "finish", "stream": stream, "watermark": 1}
        response = client.post("/ingest/turn", headers=KEY, json=finish).json()
        assert response["durable"] and not response["result"]["complete"]
        assert client.post("/ingest/turn", headers=KEY, json=finish).json() == response
        row = client.get("/calls/" + response["result"]["id"], headers=KEY).json()
        assert row["events"][-1]["text"] == "[redacted]"


def test_cancelled_stream_worker_keeps_exclusive_state(default_policy, tmp_path, monkeypatch):
    entered = Event()
    release = Event()
    original = LiveCall.offer
    stream = "9" * 32
    body = call("fixture", [turn("agent", NOTICE)], agent_id="fixture")

    def paused(self, event):
        entered.set()
        if not release.wait(5):
            raise TimeoutError
        return original(self, event)

    monkeypatch.setattr(LiveCall, "offer", paused)

    async def exercise():
        state = Runtime(configuration(tmp_path / "cancel.db"), default_policy)
        state.store = Store(tmp_path / "cancel.db")
        try:

            def decode(raw):
                return MESSAGES.validate_json(json.dumps(raw))

            await state.stream("operator", decode(start_message(body, stream)))
            first = asyncio.create_task(
                state.stream("operator", decode(next_turn(stream, body["events"][0])))
            )
            assert await asyncio.to_thread(entered.wait, 2)
            first.cancel()
            final = asyncio.create_task(
                state.stream(
                    "operator", decode({"type": "finish", "stream": stream, "watermark": 0})
                )
            )
            await asyncio.sleep(0)
            assert not final.done()
            release.set()
            await asyncio.gather(first, return_exceptions=True)
            assert (await final)["durable"]
        finally:
            release.set()
            state.store.close()

    asyncio.run(exercise())
