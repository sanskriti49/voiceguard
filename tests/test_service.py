import asyncio
import json
from hashlib import sha256
from time import sleep, time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voiceguard import hybrid
from voiceguard.adapters import KafkaAdapter, postgres_sql
from voiceguard.config import Principal, ServiceConfig
from voiceguard.ingest import load_bytes
from voiceguard.operations import Drift, distribution, drift
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app
from voiceguard.store import Store
from voiceguard.temporal import Monitor

KEY = {"x-api-key": "test-only-secret"}


def configuration(path, **updates):
    settings = {
        "database": str(path),
        "principals": [
            Principal.model_validate(
                {"name": "qa-reviewer", "key": KEY["x-api-key"], "role": "operator"}
            ),
            Principal.model_validate(
                {"name": "read-only", "key": "restricted-key-demo", "role": "viewer"}
            ),
        ],
    }
    return ServiceConfig.model_validate(settings | updates)


def fixture():
    return call(
        "fixture-private-account-381",
        [
            turn("agent", NOTICE),
            turn("customer", "Stop calling."),
            turn("agent", "I will call you every hour. Please pay today. OTP is 654829."),
        ],
        agent_id="private-agent-name",
    )


def start_message(body, stream):
    return {
        "type": "start",
        "stream": stream,
        **{
            key: body[key]
            for key in ("call_id", "authority_complete", "started_at", "account", "agent_id")
        },
    }


def next_turn(stream, event):
    return {"type": "event", "stream": stream, "event": {"kind": "turn", **event}}


def finding_signature(data):
    return {
        (row["rule_id"], row["evidence"]["event_ref"], row["evidence"]["reason"])
        for row in data["findings"]
        if row["confirmed"]
    }


def test_upload_investigate_project_review_replay_and_filters(default_policy, tmp_path):
    db = tmp_path / "service.db"
    with TestClient(create_app(configuration(db), default_policy)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/report").status_code == 401
        assert client.get("/readyz").json() == {"status": "ready"}
        body = fixture()
        result = client.post("/ingest", headers=KEY, json=body)
        assert result.status_code == 200, result.text
        persisted = result.json()["items"][0]
        assert persisted["status"] == "CRITICAL"
        call_id = persisted["id"]
        details = client.get("/calls/" + call_id, headers=KEY).json()
        assert {"PII_DISCLOSURE", "HARASSMENT", "HONOR_OPTOUT"} <= {
            item["rule_id"] for item in details["findings"]
        }
        assert details["monitor_transitions"]
        otp = next(item for item in details["findings"] if item["rule_id"] == "PII_DISCLOSURE")
        row = details["events"][2]
        marks = [m for m in row["highlights"] if m["finding"] == otp["id"]]
        assert marks and row["text"][marks[0]["start"] : marks[0]["end"]] == "[redacted]"
        note = "review call test-private-note 8777337711"
        saved = client.post(
            "/reviews",
            headers=KEY,
            json={"finding": otp["id"], "decision": "dismiss", "note": note},
        )
        assert saved.status_code == 201
        assert "review call" in saved.json()["note"]
        assert saved.json()["reviewer"] == "qa-reviewer"
        assert (
            client.post(
                "/reviews",
                headers={"x-api-key": "restricted-key-demo"},
                json={"finding": otp["id"], "decision": "confirm"},
            ).status_code
            == 403
        )
        updated = client.get("/calls/" + call_id, headers=KEY).json()
        assert updated["findings"] == details["findings"]
        assert updated["review_history"][0]["decision"] == "dismiss"
        params = {
            "rule": "PII_DISCLOSURE",
            "status": "dismiss",
            "agent": details["agent"],
            "limit": 1,
        }
        assert client.get("/violations", headers=KEY, params=params).json()["total"] == 1
        assert (
            client.get("/violations", headers=KEY, params=params | {"offset": 1}).json()["items"]
            == []
        )
        assert (
            client.get("/violations", headers=KEY, params={"search": "PAYLOAD"}).json()["total"]
            == 0
        )
        first = client.post("/replays", headers=KEY, json={"call_id": call_id}).json()
        second = client.post("/replays", headers=KEY, json={"call_id": call_id}).json()
        assert first == second
        assert "CALLING_HOURS" in first["evaluated"] and "PII_DISCLOSURE" in first["unavailable"]
        alternative = {
            "version": "qa-hours",
            "rules": [
                {
                    "id": "CALLING_HOURS",
                    "severity": "high",
                    "scope": "call",
                    "detector": "hours",
                    "params": {"start_hour": 0, "end_hour": 1, "default_timezone": "UTC"},
                    "remediation": "Use the configured window.",
                }
            ],
        }
        changed = client.post(
            "/replays", headers=KEY, json={"call_id": call_id, "policy": alternative}
        ).json()
        assert changed["added"] == ["CALLING_HOURS"] and changed["id"] != first["id"]
        assert (
            client.get("/calls/" + call_id, headers=KEY).json()["findings"] == details["findings"]
        )
        metrics = client.get("/metrics", headers=KEY).text
        assert 'voiceguard_calls_total{outcome="CRITICAL"} 1.0' in metrics
        assert "voiceguard_judge_requests_total" in metrics
        responses = str(details) + str(updated) + metrics + client.get("/report", headers=KEY).text
        for secret in (
            "private-account-381",
            "private-agent-name",
            "654829",
            "test-private-note",
            "8777337711",
        ):
            assert secret not in responses
    store = Store(db)
    dumped = "\n".join(store.conn.iterdump())
    store.close()
    assert all(
        secret not in dumped
        for secret in ("654829", "8777337711", "private-agent-name", "test-private-note")
    )


def test_stream_order_resume_final_ack_and_batch_consistency(default_policy, tmp_path):
    db = tmp_path / "stream.db"
    body = fixture()
    stream = "7" * 32
    cfg = configuration(db)
    with TestClient(create_app(cfg, default_policy)) as client:
        batch = client.post("/ingest", headers=KEY, json=body).json()["items"][0]
        original = client.get("/calls/" + batch["id"], headers=KEY).json()
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/stream"):
                pass
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/ws/stream", headers=KEY | {"origin": "https://invalid.example"}
            ):
                pass
        with client.websocket_connect(
            "/ws/stream", subprotocols=["voiceguard.v1", "key." + KEY["x-api-key"]]
        ) as ws:
            assert ws.accepted_subprotocol == "voiceguard.v1"
            ws.send_json(start_message(body, stream))
            assert ws.receive_json() == {"state": "ready", "durable": False, "watermark": -1}
            message = next_turn(stream, body["events"][1])
            ws.send_json(message)
            ack = ws.receive_json()
            assert ack["state"] == "buffered" and ack["watermark"] == -1 and not ack["durable"]
            ws.send_json(message)
            assert ws.receive_json()["state"] == "duplicate"
        assert (
            client.post(
                "/ingest/turn",
                json={"type": "finish", "stream": stream, "watermark": 2},
                headers=KEY,
            ).status_code
            == 409
        )
        for i in (0, 2):
            response = client.post(
                "/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][i])
            )
            assert response.status_code == 200
            assert response.json()["watermark"] == (1 if i == 0 else 2)
            assert "654829" not in response.text and not response.json()["durable"]
        final = {"type": "finish", "stream": stream, "watermark": 2}
        receipt = client.post("/ingest/turn", headers=KEY, json=final).json()
        assert receipt["durable"] is True
        actual = client.get("/calls/" + receipt["result"]["id"], headers=KEY).json()
        assert finding_signature(actual) == finding_signature(original)
    with TestClient(create_app(cfg, default_policy)) as client:
        again = client.post("/ingest/turn", headers=KEY, json=final).json()
        assert again["result"]["id"] == receipt["result"]["id"]
        late = client.post("/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][1]))
        assert late.status_code == 409 and late.json()["detail"] == "late_event"


def test_volatile_recovery_reorder_limit_and_idle_persistence(default_policy, tmp_path):
    body = fixture()
    stream = "8" * 32
    path = tmp_path / "replay.db"
    cfg = configuration(path, idle_seconds=0.15, reorder_window=1)
    with TestClient(create_app(cfg, default_policy)) as client:
        client.post("/ingest/turn", headers=KEY, json=start_message(body, stream))
        too_far = client.post(
            "/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][2])
        )
        assert too_far.status_code == 429 and not too_far.json()["durable"]
        assert not client.post(
            "/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][0])
        ).json()["durable"]
    with TestClient(create_app(cfg, default_policy)) as client:
        assert (
            client.post(
                "/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][0])
            ).status_code
            == 404
        )
        client.post("/ingest/turn", headers=KEY, json=start_message(body, stream))
        client.post("/ingest/turn", headers=KEY, json=next_turn(stream, body["events"][0]))
        end = time() + 3
        while time() < end:
            calls = client.get("/calls", headers=KEY).json()["items"]
            if calls:
                break
            sleep(0.08)
        assert len(calls) == 1 and calls[0]["status"] == "REVIEW" and not calls[0]["complete"]


def test_upload_limit_rate_limit_and_error_never_echoes_input(default_policy, tmp_path):
    cfg = configuration(tmp_path / "limits.db", max_request_bytes=1024, rate_per_minute=4)
    with TestClient(create_app(cfg, default_policy)) as client:
        assert client.post("/ingest", headers=KEY, content=b"x" * 1025).status_code == 413
        error = client.post("/ingest/turn", headers=KEY, json={"type": "invalid-SECRET-889"})
        assert error.status_code == 422 and "SECRET" not in error.text
        assert client.get("/calls", headers=KEY).status_code == 200
        assert client.get("/calls", headers=KEY).status_code == 200
        assert client.get("/calls", headers=KEY).status_code == 429


def test_drift_requires_support_and_detects_shift(default_policy, tmp_path):
    assert distribution([0.0, 0.0], [100.0, 100.0])[1] == 1
    db = tmp_path / "drift.db"
    with TestClient(create_app(configuration(db), default_policy)) as client:
        for pos, body in enumerate([call("clean-old", [turn("agent", NOTICE)]), fixture()]):
            result = client.post("/ingest", headers=KEY, json=body).json()["items"][0]
            a = Store(db)
            a.conn.execute(
                "UPDATE audit_meta SET completed_at=? WHERE job_id=?",
                (1000 + pos * 180, result["id"]),
            )
            a.close()
        a = Store(db)
        assert (
            drift(a, Drift(baseline_seconds=500, current_seconds=100, min_samples=2), now=1190)[
                "status"
            ]
            == "insufficient_data"
        )
        measured = drift(
            a, Drift(baseline_seconds=500, current_seconds=100, min_samples=1), now=1190
        )
        assert {"risk_ks", "risk_psi", "rule_rate:PII_DISCLOSURE"} <= set(measured["alerts"])
        a.close()


def test_adapter_kafka_ack_order_and_safe_dlq(tmp_path):
    records = []
    data = json.dumps(fixture()).encode()

    class Consumer:
        def commit(self, **_):
            records.append("committed")

    class Producer:
        def produce(self, topic, **data):
            assert b"private-raw-input" not in data["value"]
            data["on_delivery"](None, None)
            records.append(topic)

        def flush(self, _):
            return 0

    class Message:
        def value(self):
            return json.dumps(
                {"input": "a" * 32 + ".json", "checksum": sha256(data).hexdigest()}
            ).encode()

        def key(self):
            return b"a" * 64

        def partition(self):
            return 1

        def offset(self):
            return 5

    async def check():
        async def durable(raw, form):
            assert raw == data
            assert form == "json"
            records.append("audited")
            return {"durable": True}

        adapter = KafkaAdapter(Consumer(), Producer(), "audits", tmp_path, durable)
        filename = tmp_path / ("a" * 32 + ".json")
        filename.write_bytes(data)
        adapter.publish("c" * 64, "a" * 32 + ".json")
        await adapter.consume(Message())
        filename.unlink()
        with pytest.raises(FileNotFoundError):
            await adapter.consume(Message())
        filename.write_bytes(data)

        async def database_unavailable(_raw, _form):
            raise OSError("synthetic database failure")

        adapter.handle = database_unavailable
        with pytest.raises(RuntimeError, match="durability_unavailable"):
            await adapter.consume(Message())
        filename.write_bytes(data + b" ")
        await adapter.consume(Message())

        class DuplicateField(Message):
            def value(self):
                payload = super().value()
                return payload[:-1] + b', "checksum": "' + b"0" * 64 + b'"}'

        await adapter.consume(DuplicateField())

    asyncio.run(check())
    assert records == [
        "audits",
        "audited",
        "committed",
        "audits.dlq",
        "committed",
        "audits.dlq",
        "committed",
    ]


def test_postgres_translation_keeps_parameters_bound():
    query = "SELECT json_extract(f.payload,'$.severity') WHERE instr(lower(f.payload),lower(?))>0"
    sql = postgres_sql(query)
    assert "f.payload::jsonb ->> 'severity'" in sql
    assert "strpos(lower(f.payload),lower(%s))" in sql
    assert postgres_sql("INSERT OR IGNORE INTO settings VALUES (?,?)").endswith(
        "ON CONFLICT DO NOTHING"
    )


def test_bytes_parser_equivalent():
    assert load_bytes(b"[]", ".json").dead_letters[0].code == "invalid_input"


def test_stream_events_and_commit_never_scan_the_whole_ledger(
    default_policy, tmp_path, monkeypatch
):
    # Ledger-wide counts grow with history. A live event or a stream commit must not
    # pay for them; gauges use the indexed backlog query instead.
    body = fixture()
    stream = "9" * 32
    with TestClient(create_app(configuration(tmp_path / "hot.db"), default_policy)) as client:

        def forbidden(self):
            raise AssertionError("ledger-wide count on the stream path")

        monkeypatch.setattr(Store, "counts", forbidden)
        assert client.post("/ingest/turn", headers=KEY, json=start_message(body, stream)).is_success
        for event in body["events"]:
            event = event | {"sequence": body["events"].index(event)}
            reply = client.post("/ingest/turn", headers=KEY, json=next_turn(stream, event))
            assert reply.status_code == 200, reply.text
        final = {"type": "finish", "stream": stream, "watermark": len(body["events"]) - 1}
        receipt = client.post("/ingest/turn", headers=KEY, json=final)
        assert receipt.status_code == 200 and receipt.json()["durable"] is True
        metrics = client.get("/metrics", headers=KEY)
        assert metrics.status_code == 200 and b"voiceguard" in metrics.content


@pytest.mark.parametrize("incremental", [False, True], ids=["batch", "stream"])
def test_engine_change_reaudits_input_on_the_same_ledger(
    default_policy, tmp_path, monkeypatch, incremental
):
    settings = configuration(tmp_path / "history.db")
    body = call(
        "consent-history",
        [
            turn("agent", NOTICE),
            turn("customer", "Hello."),
            {
                "kind": "authority",
                "action": "verification",
                "account_id": "fixture",
                "granted": True,
            },
            {
                "kind": "authority",
                "action": "consent",
                "account_id": "fixture",
                "granted": True,
                "scope": "charge_payment",
                "max_amount_paise": 5000,
            },
            *(
                {
                    "kind": "tool",
                    "name": "charge_payment",
                    "arguments": {"account_id": "fixture", "amount_paise": 3000},
                    "idempotency_key": identifier,
                }
                for identifier in ("first", "second")
            ),
        ],
        agent_id="fixture",
    )
    stream = "b" * 32
    final = {"type": "finish", "stream": stream, "watermark": len(body["events"]) - 1}
    current_consent = Monitor.consent

    def per_charge_consent(self, frame):
        self.state.consent_used = 0
        return current_consent(self, frame)

    def submit(client):
        if incremental:
            started = client.post("/ingest/turn", headers=KEY, json=start_message(body, stream))
            assert started.raise_for_status().json()["durable"] is False
            for sequence, event in enumerate(body["events"]):
                client.post(
                    "/ingest/turn",
                    headers=KEY,
                    json=next_turn(stream, event | {"sequence": sequence}),
                ).raise_for_status()
            receipt = client.post("/ingest/turn", headers=KEY, json=final).raise_for_status().json()
            assert receipt["durable"]
            return receipt["result"]
        receipt = client.post("/ingest", headers=KEY, json=body).raise_for_status().json()
        assert receipt["durable"]
        return receipt["items"][0]

    with monkeypatch.context() as old_engine:
        old_engine.setattr(hybrid, "ENGINE_VERSION", "hybrid/5")
        old_engine.setattr(Monitor, "consent", per_charge_consent)
        with TestClient(create_app(settings, default_policy)) as client:
            first = submit(client)
            assert first["status"] == "CLEAN"

    with TestClient(create_app(settings, default_policy)) as client:
        if incremental:
            old_finish = client.post("/ingest/turn", headers=KEY, json=final)
            assert old_finish.status_code == 404
            assert old_finish.json()["detail"] == "start_or_replay_required"
        second = submit(client)
        assert second["status"] == "CRITICAL"
        assert second["id"] != first["id"]
        historical = client.get("/calls/" + first["id"], headers=KEY).raise_for_status().json()
        assert historical["status"] == "CLEAN"
        if incremental:
            retry = client.post("/ingest/turn", headers=KEY, json=final).raise_for_status().json()
            assert retry["result"]["id"] == second["id"]
        else:
            assert submit(client) == second
