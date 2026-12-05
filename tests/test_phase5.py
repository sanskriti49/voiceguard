import asyncio
import json
from threading import Event

import httpx
from fastapi.testclient import TestClient
from test_phase2 import Distress
from test_service import KEY, configuration, next_turn, start_message

from voiceguard import audit
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.models import Evidence
from voiceguard.operations import review_queue, violations
from voiceguard.runtime import Runtime
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app
from voiceguard.store import Finished, Store
from voiceguard.streaming import MESSAGES, LiveCall, Start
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


def test_noncritical_anchor_cannot_absorb_critical_uncertainty():
    observed = signal("observed", confirmed=True, start=0)
    critical = signal("critical-model", severity="critical")
    result = aggregate("fixture", "policy", None, [critical, observed, critical], [])
    assert result.status is Outcome.VIOLATION
    assert {f.rule_id for f in result.findings} == {"observed", "critical-model"}
    assert not next(f for f in result.findings if f.severity == "critical").confirmed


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
            ("possible", [signal("possible", severity="critical")], []),
        ):
            source = load_bytes(canonical(call(key, [turn("agent", NOTICE)])).encode(), ".json")
            job = store.job(source.calls[0], "fixture")
            store.register(key, [job], [])
            store.finish([Finished(job, aggregate(key, "policy", None, records, issues))])
        result = review_queue(store, limit=10, offset=0)
        assert [row["rule_id"] for row in result["items"]] == [
            "critical",
            "AUDIT_INCOMPLETE",
            "possible",
        ]
        assert result["items"][0]["open_items"] == 2 and result["total"] == 3
        assert result["items"][0]["confirmed"]
        assert not result["items"][2]["confirmed"]
        assert violations(store, limit=10, offset=0)["total"] == 4
        assert review_queue(store, rule="recorded", limit=10, offset=0)["total"] == 0
    finally:
        store.close()


def test_model_only_handoff_is_conditional_with_promotion_enabled(default_policy):
    cpu = CpuAudit(default_policy, Distress(), promote_contextual=True)
    for granted in (False, True):
        events = [turn("agent", NOTICE), turn("customer", "Can we move the appointment?")]
        if granted:
            events.append(
                {"kind": "authority", "action": "handoff", "granted": True, "account_id": "fixture"}
            )
        raw = call("conditional", events, authority_complete=True)
        item = load_bytes(canonical(raw).encode(), ".json").calls[0]
        live = LiveCall(
            Start(
                type="start",
                stream="c" * 32,
                call_id=item.call.call_id,
                account=item.call.account,
                started_at=item.call.started_at,
                authority_complete=True,
            ),
            cpu,
            12,
        )
        for event in item.call.events:
            live.offer(event)
        _, work = live.finish(live.watermark)
        for result in (cpu(item).result(), work.result()):
            findings = [f for f in result.findings if f.rule_id == "HUMAN_HANDOFF"]
            if granted:
                assert not findings
            else:
                (finding,) = findings
                assert not finding.confirmed and finding.actionable
                assert finding.sources == ("tier1",)
                assert result.status is Outcome.VIOLATION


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
        wrong = client.post("/ingest/turn", headers=KEY, json=finish | {"watermark": 2})
        assert wrong.status_code == 409
        assert wrong.json() == {"detail": "missing_sequence", "durable": False}
        reused = start_message(body, stream) | {"call_id": "another-call"}
        wrong = client.post("/ingest/turn", headers=KEY, json=reused)
        assert wrong.status_code == 409
        assert wrong.json() == {"detail": "stream_metadata_conflict", "durable": False}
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
            await asyncio.sleep(0)
            first.cancel()
            done, _ = await asyncio.wait({first}, timeout=0.05)
            assert not done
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


def test_duplicate_pending_jobs_have_one_dispatch(tmp_path, default_policy):
    item = load_bytes(canonical(call("same-id", [turn("agent", NOTICE)])).encode(), ".json").calls[
        0
    ]
    store = Store(tmp_path / "duplicate.db")
    try:
        job = store.job(item, default_policy.sha256)
        pending, duplicates, _ = store.register("same-batch", [job, job], [])
        assert pending == [job] and duplicates == 1
        assert store.counts()["received"] == 2
        assert store.counts()["pending"] == 1
    finally:
        store.close()


def test_two_stream_receipts_only_count_one_durable_audit(tmp_path, default_policy):
    raw = call("same-audit", [turn("agent", NOTICE)], agent_id="fixture")
    with TestClient(create_app(configuration(tmp_path / "receipts.db"), default_policy)) as client:
        ids = []
        for stream in ("1" * 32, "2" * 32):
            client.post(
                "/ingest/turn", headers=KEY, json=start_message(raw, stream)
            ).raise_for_status()
            client.post(
                "/ingest/turn", headers=KEY, json=next_turn(stream, raw["events"][0])
            ).raise_for_status()
            result = (
                client.post(
                    "/ingest/turn",
                    headers=KEY,
                    json={"type": "finish", "stream": stream, "watermark": 0},
                )
                .raise_for_status()
                .json()
            )
            assert result["durable"]
            ids.append(result["result"]["id"])
        assert ids[0] == ids[1]
        metrics = client.get("/metrics", headers=KEY).raise_for_status().text
        assert "voiceguard_events_total 1.0" in metrics
        assert 'voiceguard_calls_total{outcome="CLEAN"} 1.0' in metrics


def test_upload_reservation_blocks_second_body_and_recovers(tmp_path, default_policy):
    async def exercise():
        app = create_app(configuration(tmp_path / "upload.db"), default_policy)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://fixture", headers=KEY
            ) as client,
        ):
            reading = asyncio.Event()
            release = asyncio.Event()

            async def partial():
                reading.set()
                yield b"["
                await release.wait()
                yield b"]"

            first = asyncio.create_task(client.post("/ingest", content=partial()))
            try:
                await asyncio.wait_for(reading.wait(), 2)
                response = await client.post("/ingest", content=b"[]")
                assert response.status_code == 429
            finally:
                release.set()
                assert (await first).status_code == 422
            good = await client.post("/ingest", json=call("next", [turn("agent", NOTICE)]))
            assert good.status_code == 200 and good.json()["durable"]

    asyncio.run(exercise())
