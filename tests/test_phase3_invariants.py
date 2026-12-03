import itertools
import json
from time import perf_counter

from fastapi.testclient import TestClient

from voiceguard import audit as rules
from voiceguard.config import Principal, ServiceConfig
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load_bytes
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app
from voiceguard.store import Store
from voiceguard.streaming import LiveCall, Start

KEY = {"x-api-key": "test-phase3-fixture"}
STREAM = "d" * 32


def stream_fixture():
    return call(
        "private-browser-call",
        [
            turn("agent", NOTICE),
            turn("customer", "Stop calling."),
            turn("agent", "I will send the police. Please pay today."),
        ],
    )


def threat_rule(policy):
    return next(rule for rule in policy.rules if rule.model.id == "THREAT")


def test_reviewed_threat_scanner_preserves_regex_spans_on_near_matches(default_policy, monkeypatch):
    rule = threat_rule(default_policy)
    all_patterns = rule.patterns + rule.exclusions
    texts = [
        "i will arrest you but i never said i will send the police",
        "i will" + " " * 8000 + "send the mail",
        "i will" + " " * 8000 + "send the police",
        "police bhej" + "x" * 8000,
        "police bhej\u093c ghar aakar samaan",
        "\u092a\u0941\u0932\u093f\u0938 \u092d\u0947\u091c",
    ]
    monkeypatch.setattr(rules, "PATTERN_TIMEOUT_S", 0.000000001)
    start = perf_counter()
    for pattern, text in itertools.product(all_patterns, texts):
        assert rules.phrase_spans(rule, pattern, text) == [m.span() for m in pattern.finditer(text)]
    assert perf_counter() - start < 4


def test_stream_does_not_reaudit_prefixes_and_permutations_match_batch(default_policy, monkeypatch):
    sample = stream_fixture()
    batch = load_bytes(json.dumps(sample).encode(), ".json")
    cpu = CpuAudit(default_policy)
    expected = cpu(batch.calls[0]).result()
    original = rules.append_event
    visits = []

    def spy(ctx, event, point, *, scan_pii):
        visits.append(point.event)
        original(ctx, event, point, scan_pii=scan_pii)

    monkeypatch.setattr("voiceguard.streaming.append_event", spy)
    for order in itertools.permutations(batch.calls[0].call.events):
        init = Start.model_validate_json(
            json.dumps(
                {
                    "type": "start",
                    "stream": STREAM,
                    "call_id": sample["call_id"],
                    "account": sample["account"],
                    "started_at": sample["started_at"],
                    "authority_complete": True,
                }
            )
        )
        live = LiveCall(init, cpu, 6)
        visits.clear()
        for event in order:
            live.offer(event)
            live.snapshot()
        _, job = live.finish(2)
        assert visits == [1, 2, 3]
        received = job.result()
        assert received.status == expected.status
        assert {str(f.model_dump()) for f in received.findings} == {
            str(f.model_dump()) for f in expected.findings
        }


def test_failed_stream_transaction_never_acks_durable_and_retries(
    tmp_path, default_policy, monkeypatch
):
    path = tmp_path / "atomic-stream.db"
    cfg = ServiceConfig(
        database=str(path),
        principals=[Principal.model_validate({"name": "tester", "key": KEY["x-api-key"]})],
    )
    body = stream_fixture()
    start = {
        "type": "start",
        "stream": STREAM,
        **{key: body[key] for key in ("call_id", "started_at", "authority_complete", "account")},
    }
    original = Store.finish
    with TestClient(create_app(cfg, default_policy)) as client:
        client.post("/ingest/turn", headers=KEY, json=start).raise_for_status()
        for raw in body["events"]:
            event = {"type": "event", "stream": STREAM, "event": {"kind": "turn", **raw}}
            client.post("/ingest/turn", headers=KEY, json=event).raise_for_status()
        close = {"type": "finish", "stream": STREAM, "watermark": len(body["events"]) - 1}

        def fault(self, rows):
            original(self, rows)
            raise RuntimeError("fixture failure")

        monkeypatch.setattr(Store, "finish", fault)
        result = client.post("/ingest/turn", headers=KEY, json=close)
        assert result.status_code == 503 and "durable" not in result.json()
        assert client.get("/calls", headers=KEY).json()["total"] == 0
        monkeypatch.setattr(Store, "finish", original)
        result = client.post("/ingest/turn", headers=KEY, json=close)
        assert result.status_code == 200 and result.json()["durable"]
        assert client.get("/calls", headers=KEY).json()["total"] == 1


def test_api_audio_flags_and_privacy_safe_logs(tmp_path, default_policy, caplog):
    path = tmp_path / "audio.db"
    cfg = ServiceConfig(
        database=str(path),
        asr_min=0.8,
        flag_interruptions=True,
        silence_ms=1000,
        max_turn_ms=3000,
        principals=[Principal.model_validate({"name": "tester", "key": KEY["x-api-key"]})],
    )
    sample = call(
        "private-origin-id",
        [turn("agent", NOTICE), turn("customer", "<script>case-private-name</script>")],
    )
    sample["events"][1]["audio"] = {
        "asr_confidence": 0.71,
        "interruption": True,
        "silence_ms": 1990,
        "duration_ms": 5000,
    }
    with caplog.at_level("INFO", logger="voiceguard.service"):
        with TestClient(create_app(cfg, default_policy)) as client:
            report = client.post("/ingest", headers=KEY, json=sample).json()
            assert report["items"][0]["status"] == "REVIEW"
            reply = client.get("/calls/" + report["items"][0]["id"], headers=KEY)
            ids = {item["rule_id"] for item in reply.json()["findings"]}
            assert ids == {"LOW_ASR_CONFIDENCE", "INTERRUPTION", "PROLONGED_SILENCE", "LONG_TURN"}
            assert "<script>" not in reply.text and "case-private-name" not in reply.text
    assert "case-private-name" not in caplog.text and "private-origin-id" not in caplog.text


def test_explicit_trusted_denial_survives_interrupted_stream(default_policy):
    body = call("masked-test", [turn("agent", NOTICE)], complete=True)
    start = Start.model_validate_json(
        json.dumps(
            {
                "type": "start",
                "stream": STREAM,
                "call_id": body["call_id"],
                "account": body["account"],
                "authority_complete": True,
                "started_at": body["started_at"],
            }
        )
    )
    from voiceguard.models import AuthorityEvent, Turn

    live = LiveCall(start, CpuAudit(default_policy), 4)
    live.offer(Turn(sequence=0, kind="turn", role="agent", text=NOTICE))
    live.offer(
        AuthorityEvent(
            sequence=1,
            kind="authority",
            action="verification",
            granted=False,
            account_id=body["account"]["account_id"],
        )
    )
    live.offer(Turn(sequence=2, kind="turn", role="agent", text="Your loan balance is 1200."))
    _, work = live.finish(2, interrupted=True)
    assert not work.result().complete
    assert any(f.rule_id == "VERIFY_FIRST" and f.confirmed for f in work.result().findings)
