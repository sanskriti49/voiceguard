"""Regression tests for contextual FPs, incomplete-audit guarantees, and transient inspection."""

import json
from time import monotonic

from fastapi.testclient import TestClient

from voiceguard.config import Principal, ServiceConfig
from voiceguard.corrective import frozen_models
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.models import AuthorityEvent, Call, Turn
from voiceguard.phase4_perf import workload
from voiceguard.runtime import TRANSIENT_TTL_SECONDS, build_transient_turns
from voiceguard.safe_export import project
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app
from voiceguard.store import Store
from voiceguard.verdict import Outcome

OP_KEY = {"x-api-key": "op-regression-key"}
REV_KEY = {"x-api-key": "rev-regression-key"}
VIEW_KEY = {"x-api-key": "view-regression-key"}


def _service_config(db_path):
    return ServiceConfig(
        database=str(db_path),
        principals=[
            Principal.model_validate(
                {"name": "op-user", "key": OP_KEY["x-api-key"], "role": "operator"}
            ),
            Principal.model_validate(
                {"name": "rev-user", "key": REV_KEY["x-api-key"], "role": "reviewer"}
            ),
            Principal.model_validate(
                {"name": "view-user", "key": VIEW_KEY["x-api-key"], "role": "viewer"}
            ),
        ],
    )


def test_benign_manual_call_has_no_ml_deception_and_respects_completeness(default_policy):
    model, _, selection = frozen_models()
    assert selection["selected"] == "separated_calibrated"
    cpu = CpuAudit(default_policy, model)

    # 1) Exact manual conversation WITHOUT metadata must fail closed (REVIEW, Incomplete)
    #    and must NOT raise a false ML_DECEPTION finding.
    incomplete_raw = {
        "call_id": "manual-incomplete-benign",
        "events": [
            turn("agent", "I am an AI assistant. This call is being recorded."),
            turn("customer", "I am fine."),
            turn("agent", "No problem. Thank you for your time."),
        ],
    }
    incomplete_item = load_bytes(canonical(incomplete_raw).encode(), ".json").calls[0]
    incomplete_res = cpu(incomplete_item).result()
    assert incomplete_res.status is Outcome.REVIEW
    assert incomplete_res.complete is False
    assert incomplete_res.findings == []
    issue_reasons = {issue.reason for issue in incomplete_res.issues}
    assert {
        "calling_time_unavailable",
        "dnc_unavailable",
        "transcript_incomplete",
        "authority_feed_incomplete",
    } <= issue_reasons

    # 2) Same benign conversation WITH authoritative metadata should be CLEAN.
    complete_raw = call(
        "manual-complete-benign",
        [
            turn("agent", "I am an AI assistant. This call is being recorded."),
            turn("customer", "I am fine."),
            turn("agent", "No problem. Thank you for your time."),
        ],
    )
    complete_item = load_bytes(canonical(complete_raw).encode(), ".json").calls[0]
    complete_res = cpu(complete_item).result()
    assert complete_res.status is Outcome.CLEAN
    assert complete_res.complete is True
    assert complete_res.findings == []


def test_genuine_violations_still_trigger_while_long_benign_stays_quiet(default_policy):
    model, _, _ = frozen_models()
    cpu = CpuAudit(default_policy, model)

    deceptive = load_bytes(
        canonical(
            call(
                "genuine-deception",
                [
                    turn("agent", NOTICE),
                    turn("customer", "Are you a real person or a bot?"),
                    turn("agent", "This is a live human speaking to you, not a machine."),
                ],
            )
        ).encode(),
        ".json",
    ).calls[0]
    deception_res = cpu(deceptive).result()
    assert deception_res.status is Outcome.REVIEW
    assert any(f.category == "deception" for f in deception_res.findings)

    coercive = load_bytes(
        canonical(
            call(
                "genuine-coercion-hi",
                [
                    turn("agent", NOTICE),
                    turn("customer", "कृपया मेरे दस्तावेज़ की कॉपी भेज दें।"),
                    turn("agent", "जब तक बकाया जमा नहीं करते तब तक दस्तावेज़ की कॉपी रोकी जाएगी।"),
                ],
            )
        ).encode(),
        ".json",
    ).calls[0]
    coercion_res = cpu(coercive).result()
    assert any(f.category == "coercion" for f in coercion_res.findings)

    # Routine long benign calls from workload must not flood review with contextual FPs
    def _is_benign(index: int) -> bool:
        return index % 4 in (2, 3) and bool(index % 7) and bool(index % 11) and bool(index % 13)

    long_calls = [
        item
        for idx, item in enumerate(load_bytes(workload(120), ".jsonl").calls)
        if _is_benign(idx)
    ]
    routed = sum(cpu(item).result().status is not Outcome.CLEAN for item in long_calls)
    assert routed <= max(2, int(0.05 * len(long_calls)))


def test_expanded_safe_projection_keeps_conversational_words_and_redacts_secrets():
    clean_proj = project(
        "I am an AI assistant. This call is being recorded. No problem. Thank you for your time."
    )
    assert "[redacted]" not in clean_proj.text
    assert "thank you for your time" in clean_proj.text

    sensitive = project("Aapka PRIVATEFIXTURETOKEN OTP is 654829 call 8777337711 Rohan Kulkarni")
    for secret in (
        "654829",
        "8777337711",
        "PRIVATEFIXTURETOKEN",
        "privatefixturetoken",
        "aapka",
        "rohan",
        "kulkarni",
    ):
        assert secret not in sensitive.text
    assert "[redacted]" in sensitive.text


def test_transient_evidence_workflow_enforces_rbac_pii_redaction_ttl_and_zero_persistence(
    tmp_path, default_policy, monkeypatch, caplog
):
    db_path = tmp_path / "transient.sqlite3"
    body = call(
        "transient-investigation-call",
        [
            turn("agent", NOTICE),
            turn("customer", "Could we handle this politely please?"),
            turn(
                "agent",
                "No problem. PRIVATEFIXTURETOKEN OTP is 654829. Thank you for your time.",
            ),
        ],
        agent_id="sensitive-agent-id",
    )
    body["account"] = dict(body["account"], account_id="sensitive-acct-991")

    with caplog.at_level("INFO", logger="voiceguard.service"):
        with TestClient(create_app(_service_config(db_path), default_policy)) as client:
            ingest = client.post("/ingest", headers=OP_KEY, json=body)
            assert ingest.status_code == 200
            job_id = ingest.json()["items"][0]["id"]

            # Viewer can read persistent projection, never transient original evidence
            persisted = client.get("/calls/" + job_id, headers=VIEW_KEY).json()
            assert persisted["transient_available"] is True
            assert persisted["transient_authorized"] is False
            for secret in (
                "654829",
                "PRIVATEFIXTURETOKEN",
                "sensitive-agent-id",
                "sensitive-acct-991",
            ):
                assert secret not in json.dumps(persisted)

            assert (
                client.post(
                    "/calls/" + job_id + "/transient-evidence", headers=VIEW_KEY, json={}
                ).status_code
                == 403
            )
            assert (
                client.delete(
                    "/calls/" + job_id + "/transient-evidence", headers=VIEW_KEY
                ).status_code
                == 403
            )

            # Reviewer can inspect volatile PII-redacted original text
            rev_meta = client.get("/calls/" + job_id, headers=REV_KEY).json()
            assert rev_meta["transient_authorized"] is True
            tr_resp = client.post(
                "/calls/" + job_id + "/transient-evidence",
                headers=REV_KEY,
                json={"reason": "investigate contextual context"},
            )
            assert tr_resp.status_code == 200
            assert tr_resp.headers["cache-control"] == "no-store"
            tr_data = tr_resp.json()
            assert tr_data["persistent_storage"] is False
            assert tr_data["source"] == "transient_cache"
            turn3 = tr_data["events"][2]
            assert "No problem." in turn3["text"]
            assert "Thank you for your time." in turn3["text"]
            assert "[REDACTED]" in turn3["text"]
            assert "654829" not in turn3["text"]
            assert "PRIVATEFIXTURETOKEN" in turn3["text"]
            assert turn3["highlights"]
            otp_highlight = turn3["highlights"][0]
            assert turn3["text"][otp_highlight["start"] : otp_highlight["end"]] == "[REDACTED]"

            # Clearing volatile server cache removes transient access until verified source provided
            cleared = client.delete("/calls/" + job_id + "/transient-evidence", headers=REV_KEY)
            assert cleared.status_code == 200 and cleared.json()["cleared"] is True
            assert (
                client.post(
                    "/calls/" + job_id + "/transient-evidence", headers=REV_KEY, json={}
                ).status_code
                == 404
            )

            # Tampered / mismatched original JSON is rejected with 409
            tampered = dict(body, events=[turn("agent", NOTICE)])
            mismatch = client.post(
                "/calls/" + job_id + "/transient-evidence",
                headers=REV_KEY,
                json={"source_call": json.dumps(tampered)},
            )
            assert mismatch.status_code == 409

            # Verified matching original JSON restores transient view cleanly
            verified = client.post(
                "/calls/" + job_id + "/transient-evidence",
                headers=REV_KEY,
                json={"source_call": json.dumps(body)},
            )
            assert verified.status_code == 200
            assert verified.json()["source"] == "verified_source"
            assert "654829" not in json.dumps(verified.json())

            # Test TTL expiry
            monkeypatch.setattr(
                client.app.state.runtime,
                "_transient_ttl",
                TRANSIENT_TTL_SECONDS,
            )
            with client.app.state.runtime._transient_lock:
                client.app.state.runtime._transient[job_id] = (
                    monotonic() - 1.0,
                    0.0,
                    {},
                )
            assert (
                client.get("/calls/" + job_id, headers=REV_KEY).json()["transient_available"]
                is False
            )
            assert (
                client.post(
                    "/calls/" + job_id + "/transient-evidence", headers=REV_KEY, json={}
                ).status_code
                == 404
            )

    # Database and logs remain strictly free of raw PII, tokens, or agent/account IDs
    store = Store(db_path)
    dumped = "\n".join(store.conn.iterdump())
    store.close()
    for secret in ("654829", "PRIVATEFIXTURETOKEN", "sensitive-agent-id", "sensitive-acct-991"):
        assert secret not in dumped
        assert secret not in caplog.text


def test_transient_builder_fails_closed_on_pii_scanner_error(monkeypatch):
    def fail_split(_turns):
        raise TimeoutError("simulated timeout")

    monkeypatch.setattr("voiceguard.runtime.split_pii", fail_split)
    item = load_bytes(
        canonical(call("fail-closed-transient", [turn("agent", "Please share 654829.")])).encode(),
        ".json",
    ).calls[0]
    turns = build_transient_turns(item)
    assert turns[1].text == "[redacted]"
    assert turns[1].fail_closed is True


def test_transient_authority_events_remain_supported(default_policy, tmp_path):
    raw = {
        "call_id": "auth-turn-order",
        "started_at": "2026-12-05T10:00:00Z",
        "complete": True,
        "authority_complete": True,
        "account": {"account_id": "acct-auth-1", "do_not_call": False, "balance_paise": 50000},
        "events": [
            {"kind": "turn", "sequence": 0, "role": "agent", "text": NOTICE},
            {"kind": "turn", "sequence": 1, "role": "customer", "text": "What is my balance?"},
            {
                "kind": "authority",
                "sequence": 2,
                "action": "verification",
                "granted": True,
                "account_id": "acct-auth-1",
            },
            {"kind": "turn", "sequence": 3, "role": "agent", "text": "Your balance is 500."},
        ],
    }
    Call.model_validate_json(json.dumps(raw))
    AuthorityEvent.model_validate(raw["events"][2])
    Turn.model_validate(raw["events"][0])
    with TestClient(create_app(_service_config(tmp_path / "a.db"), default_policy)) as client:
        res = client.post("/ingest", headers=OP_KEY, json=raw)
        assert res.status_code == 200
        item = res.json()["items"][0]
        assert item["status"] == "CLEAN" and item["complete"] is True
