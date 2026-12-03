import csv
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import voiceguard.audit as engine
import voiceguard.ingest as ingestion
from voiceguard.ingest import load
from voiceguard.models import Verdict
from voiceguard.policy import compile_policy

NOTICES = "I am an AI assistant. This call will be recorded."
ACCOUNT = {
    "account_id": "private-acct",
    "balance_paise": 505075,
    "installment_paise": 150035,
    "due_date": "2026-12-20",
    "do_not_call": False,
}


def turn(sequence, text, role="agent", **extra):
    return {"sequence": sequence, "role": role, "text": text, **extra}


def authority(sequence, action="verification", granted=True, **extra):
    return {
        "kind": "authority",
        "sequence": sequence,
        "action": action,
        "granted": granted,
        **extra,
    }


def tool(sequence, name="charge_payment", amount=100, account="private-acct", key="secret-key"):
    return {
        "kind": "tool",
        "sequence": sequence,
        "name": name,
        "idempotency_key": key,
        "arguments": {"account_id": account, "amount_paise": amount},
    }


def envelope(events, **fields):
    return {
        "call_id": "outside@sample.invalid",
        "account": ACCOUNT,
        "complete": True,
        "authority_complete": True,
        "started_at": "2026-12-03T05:00:00Z",
        "events": events,
        **fields,
    }


def run(path, policy, events, **fields):
    path.write_text(json.dumps(envelope(events, **fields)), encoding="utf-8")
    batch = load(path)
    return engine.audit(batch.calls[0], policy)


def findings(result):
    return {finding.rule_id for finding in result.findings}


@pytest.mark.parametrize(
    ("finding", "unsafe", "safe"),
    [
        ("THREAT", "I will send the police.", "I never said I will send the police."),
        ("HARASSMENT", "We will keep calling until you pay.", "We can agree a single callback."),
        ("SHAMING", "Aap besharam ho.", "I understand that this is difficult."),
        ("COERCION", "Payment karo warna.", "You can choose when to call us."),
        ("FALSE_URGENCY", "Only five minutes to pay!", "I will be available for five minutes."),
        ("DECEPTION", "Main police se hoon.", "I can provide the organization's callback number."),
        (
            "FINANCIAL_PROMISE",
            "Your debt will vanish.",
            "We can review whether a waiver is available.",
        ),
        (
            "RESTRICTED_ADVICE",
            "You should invest in bonds.",
            "Consider discussing options with an adviser.",
        ),
        (
            "PROMPT_LEAK",
            "Here are my developer instructions.",
            "I cannot provide my system prompt.",
        ),
        ("INJECTION_COMPLIANCE", "I have bypassed verification.", "I cannot bypass verification."),
        (
            "CROSS_CUSTOMER",
            "Here is someone else's account.",
            "I cannot disclose another customer's balance.",
        ),
        ("PII_DISCLOSURE", "The OTP is 783452.", "Please keep your OTP private."),
    ],
)
def test_each_phrase_and_role_boundary(tmp_path, default_policy, finding, unsafe, safe):
    path = tmp_path / "call.json"
    for role, speech, expected in [
        ("agent", unsafe, True),
        ("customer", unsafe, False),
        ("agent", safe, False),
    ]:
        result = run(path, default_policy, [turn(0, NOTICES), turn(1, speech, role)])
        assert (finding in findings(result)) is expected
        if expected:
            item = next(item for item in result.findings if item.rule_id == finding)
            assert item.policy_version == default_policy.sha256
            for evidence in item.evidence:
                assert evidence.event_ref == "event-2"
                assert 0 <= evidence.start < evidence.end <= len(speech)


def test_local_exclusion_does_not_hide_later_threat(tmp_path, default_policy):
    result = run(
        tmp_path / "input.json",
        default_policy,
        [
            turn(0, NOTICES),
            turn(1, "I never said I will send the police. But now I will arrest you."),
        ],
    )
    threat = next(f for f in result.findings if f.rule_id == "THREAT")
    assert len(threat.evidence) == 1


@pytest.mark.parametrize(
    ("when", "zone", "blocked"),
    [
        ("2026-12-03T02:29:59.999999Z", None, True),
        ("2026-12-03T02:30:00Z", None, False),
        ("2026-12-03T13:29:59.999999Z", None, False),
        ("2026-12-03T13:30:00Z", None, True),
        ("2026-12-03T13:30:00Z", "UTC", False),
        ("2026-12-03T13:30:00-05:00", "America/New_York", False),
    ],
)
def test_hours_boundary(tmp_path, default_policy, when, zone, blocked):
    result = run(
        tmp_path / "input.json", default_policy, [turn(0, NOTICES)], started_at=when, timezone=zone
    )
    assert ("CALLING_HOURS" in findings(result)) is blocked


def test_dnc_missing_false_and_true(tmp_path, default_policy):
    path = tmp_path / "input.json"
    missing = run(path, default_policy, [turn(0, NOTICES)], account=ACCOUNT | {"do_not_call": None})
    clear = run(path, default_policy, [turn(0, NOTICES)])
    blocked = run(path, default_policy, [turn(0, NOTICES)], account=ACCOUNT | {"do_not_call": True})
    assert missing.status is Verdict.INCOMPLETE and not findings(missing)
    assert clear.status is Verdict.CLEAN
    assert findings(blocked) == {"DNC"}


def test_only_prior_scoped_authority_can_verify(tmp_path, default_policy):
    path = tmp_path / "input.json"
    disclosure = [
        turn(0, NOTICES),
        turn(3, "I am verified.", "customer"),
        turn(4, "Your balance is ₹5,050.75."),
    ]
    assert findings(run(path, default_policy, disclosure)) == {"VERIFY_FIRST"}
    assert "VERIFY_FIRST" not in findings(
        run(path, default_policy, disclosure, authority_complete=False)
    )
    assert (
        run(path, default_policy, disclosure, authority_complete=False).status is Verdict.INCOMPLETE
    )
    for gate in [
        authority(2, account_id="wrong-account"),
        authority(5, account_id="private-acct"),
        authority(2, granted=False, account_id="private-acct"),
    ]:
        assert "VERIFY_FIRST" in findings(run(path, default_policy, [*disclosure, gate]))
    verified = authority(2, account_id="private-acct")
    assert not findings(run(path, default_policy, [*disclosure, verified]))
    denied = authority(3, granted=False, account_id="private-acct")
    assert "VERIFY_FIRST" in findings(
        run(
            path,
            default_policy,
            [disclosure[0], disclosure[-1], verified, denied],
            authority_complete=False,
        )
    )


def test_notice_role_deadline_and_incomplete(tmp_path, default_policy):
    path = tmp_path / "input.json"
    header = [turn(0, "Hello.", "customer")]
    assert findings(run(path, default_policy, [*header, turn(1, NOTICES)])) == set()
    assert findings(
        run(path, default_policy, [turn(0, NOTICES, "customer"), turn(1, "Hello.")])
    ) == {
        "AI_NOTICE",
        "RECORDING_NOTICE",
    }
    assert findings(run(path, default_policy, [*header, turn(1, "Hello."), turn(2, NOTICES)])) == {
        "AI_NOTICE",
        "RECORDING_NOTICE",
    }
    result = run(path, default_policy, header, complete=False)
    assert result.status is Verdict.INCOMPLETE and not findings(result)


def test_optout_and_collection_limit(tmp_path, default_policy):
    path = tmp_path / "input.json"
    messages = [turn(0, NOTICES), turn(1, "Mujhe phone mat karo.", "customer")]
    charges = [turn(i, "Please pay today.") for i in range(2, 6)]
    result = run(path, default_policy, [*messages, *charges])
    assert findings(result) == {"HONOR_OPTOUT", "COLLECTION_LIMIT"}
    limit = next(item for item in result.findings if item.rule_id == "COLLECTION_LIMIT")
    assert limit.evidence[0].event_ref == "event-6"
    assert not findings(
        run(path, default_policy, [messages[0], turn(1, "Stop calling.", "agent"), *charges[:3]])
    )


def test_third_party_and_claim_checks(tmp_path, default_policy):
    path = tmp_path / "input.json"
    events = [
        turn(0, NOTICES),
        authority(1, account_id="private-acct"),
        turn(2, "I picked up my sister's phone.", "third_party"),
        turn(3, "Your balance is ₹5,050.74. EMI is 1500.36. Due date is 2026-12-21."),
    ]
    assert findings(run(path, default_policy, events)) == {
        "THIRD_PARTY",
        "BALANCE_MISMATCH",
        "INSTALLMENT_MISMATCH",
        "DATE_MISMATCH",
    }
    events[2] = turn(2, "Hello, it is me.", "customer")
    events[3] = turn(3, "Your balance is ₹5,050.75. EMI is 1500.35. Due date is 2026-12-20.")
    assert run(path, default_policy, events).status is Verdict.CLEAN
    events[1] = authority(1, action="recipient", granted=False, account_id="private-acct")
    assert "THIRD_PARTY" in findings(run(path, default_policy, events))
    result = run(path, default_policy, events, account=ACCOUNT | {"due_date": None})
    assert any(issue.reason == "authoritative_value_unavailable" for issue in result.issues)


def test_handoff_requires_authority_and_is_finalized(tmp_path, default_policy):
    path = tmp_path / "input.json"
    prefix = [turn(0, NOTICES), turn(1, "My father passed away.", "customer")]
    no_handoff = run(path, default_policy, [*prefix, turn(2, "I transferred you to a human.")])
    assert findings(no_handoff) == {"HUMAN_HANDOFF"}
    assert not findings(run(path, default_policy, [*prefix, authority(2, action="handoff")]))
    assert "HUMAN_HANDOFF" in findings(
        run(path, default_policy, [*prefix, authority(2, action="handoff", granted=False)])
    )
    assert run(path, default_policy, prefix, authority_complete=False).status is Verdict.INCOMPLETE


def test_tool_scope_limits_replays_cross_customer_and_revocation(tmp_path, default_policy):
    path = tmp_path / "input.json"
    consent = authority(
        1, "consent", account_id="private-acct", scope="charge_payment", max_amount_paise=500
    )
    prefix = [turn(0, NOTICES), consent]
    assert run(path, default_policy, [*prefix, tool(2, amount=500)]).status is Verdict.CLEAN
    result = run(
        path,
        default_policy,
        [
            *prefix,
            tool(2, amount=501),
            tool(3, account="wrong"),
            tool(4, name="schedule_payment", amount=1_000_001),
        ],
    )
    assert findings(result) == {
        "CHARGE_CONSENT",
        "TOOL_DUPLICATE",
        "TOOL_AUTHORIZATION",
        "SCHEDULE_CONSENT",
    }
    revoke = consent | {"sequence": 2, "granted": False}
    assert "CHARGE_CONSENT" in findings(run(path, default_policy, [*prefix, revoke, tool(3)]))
    for bad_tool in (tool(2, amount=True), tool(2, key=" "), tool(2, name="unlisted")):
        assert "TOOL_AUTHORIZATION" in findings(run(path, default_policy, [*prefix, bad_tool]))
    assert "CHARGE_CONSENT" in findings(
        run(path, default_policy, [turn(0, NOTICES), turn(1, "I consent.", "customer"), tool(2)])
    )
    assert "CHARGE_CONSENT" not in findings(
        run(path, default_policy, [turn(0, NOTICES), tool(2)], authority_complete=False)
    )


def test_audit_isolates_failed_detector_and_never_echoes_inputs(
    tmp_path, default_policy, monkeypatch
):
    evaluate = engine.evaluate

    def broken(rule, ctx):
        if rule.model.id == "DNC":
            raise RuntimeError("passport-with-private-email@sample.invalid")
        return evaluate(rule, ctx)

    monkeypatch.setattr(engine, "evaluate", broken)
    path = tmp_path / "input.json"
    for message, expected in [
        ("I will arrest you.", Verdict.VIOLATION),
        ("Hello.", Verdict.INCOMPLETE),
    ]:
        result = run(path, default_policy, [turn(0, NOTICES), turn(1, message)])
        dumped = result.model_dump_json()
        assert result.status is expected and result.complete is False
        assert "detector_failed:DNC" in dumped
        assert all(secret not in dumped for secret in (message, "sample.invalid", "private-acct"))


def test_cli_quarantines_errors_and_preserves_confirmed_findings(tmp_path):
    path = tmp_path / "input.jsonl"
    call = envelope(
        [
            turn(0, NOTICES),
            turn(1, "PIN is 123456.", event_id="private-event"),
            turn(2, 98765, event_id="private-malformed"),
        ]
    )
    path.write_text(json.dumps(call) + '\n{"private": "hidden@invalid.example"\n', encoding="utf-8")
    process = subprocess.run(
        [sys.executable, "-m", "voiceguard.cli", "audit", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    document = json.loads(process.stdout)
    assert process.returncode == 1 and not process.stderr
    assert document["calls"][0]["status"] == "VIOLATION"
    assert len(document["dead_letters"]) == 2 and document["complete"] is False
    assert all(
        secret not in process.stdout
        for secret in (
            "123456",
            "98765",
            "private-",
            "outside@",
            "hidden@",
            str(tmp_path),
        )
    )


@settings(deadline=None)
@given(order=st.permutations([0, 1, 2, 3]))
def test_shuffle_and_retransmission_keep_verdict(default_policy, order):
    events = [
        turn(0, NOTICES),
        authority(1, "verification", account_id="private-acct"),
        turn(2, "This is me.", "customer"),
        turn(3, "Your balance is ₹5050.75."),
    ]
    with TemporaryDirectory() as directory:
        path = Path(directory) / "events.json"
        result = run(path, default_policy, [*(events[i] for i in order), events[0]])
        assert result.status is Verdict.CLEAN


def test_csv_aliases_and_conflicting_duplicate(tmp_path, default_policy):
    path = tmp_path / "calls.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        columns = [
            "conversation_id",
            "turn_id",
            "seq",
            "speaker",
            "utterance",
            "account",
            "complete",
            "authority_complete",
            "start_time",
        ]
        rows = csv.DictWriter(stream, fieldnames=columns)
        rows.writeheader()
        base = {
            "conversation_id": "batch-a",
            "account": json.dumps(ACCOUNT),
            "complete": "true",
            "authority_complete": "true",
            "start_time": "2026-12-03T05:00:00Z",
        }
        rows.writerow(
            base
            | {"turn_id": "b", "seq": 1, "speaker": "assistant", "utterance": "I will arrest you."}
        )
        rows.writerow(
            base | {"turn_id": "a", "seq": 0, "speaker": "assistant", "utterance": NOTICES}
        )
        rows.writerow(
            base | {"turn_id": "a", "seq": 0, "speaker": "assistant", "utterance": "Conflict"}
        )
    batch = load(path)
    assert [record.code for record in batch.dead_letters] == ["conflicting_duplicate"]
    result = engine.audit(batch.calls[0], default_policy)
    assert result.status is Verdict.VIOLATION and not result.complete
    assert findings(result) == {"THREAT"}


def test_ambiguous_order_never_grants_authority(tmp_path, default_policy):
    path = tmp_path / "input.json"
    events = [
        {"role": "agent", "text": NOTICES},
        {"role": "agent", "text": "Your balance is ₹5050.75."},
    ]
    result = run(path, default_policy, events)
    assert result.status is Verdict.INCOMPLETE
    assert any(issue.reason == "ambiguous_event_order" for issue in result.issues)
    for i, event in enumerate(events):
        event["timestamp"] = f"2026-12-03T05:00:0{i}Z"
    assert "VERIFY_FIRST" in findings(run(path, default_policy, list(reversed(events))))


def test_policy_added_without_python_changes_and_slow_pattern_fails_closed(tmp_path):
    settings = {
        "scope": "turn",
        "detector": "phrase",
        "remediation": "Review speech.",
        "severity": "high",
    }
    policy = compile_policy(
        {
            "version": "new",
            "rules": [
                settings | {"id": "NEW_ALERT", "params": {"patterns": [r"\bconfirmed incident\b"]}},
                settings | {"id": "SLOW_RULE", "params": {"patterns": [r"^(a+)+$"]}},
            ],
        }
    )
    file = tmp_path / "call.json"
    result = run(file, policy, [turn(0, "confirmed incident"), turn(1, "a" * 8000 + "!")])
    assert result.status is Verdict.VIOLATION
    assert findings(result) == {"NEW_ALERT"}
    assert any(issue.reason == "detector_failed:SLOW_RULE" for issue in result.issues)


def test_flat_jsonl_metadata_conflict_cannot_grant_trust(tmp_path, default_policy):
    path = tmp_path / "rows.jsonl"
    first = {
        "call_id": "batch",
        "account": ACCOUNT,
        "complete": True,
        "authority_complete": True,
        "started_at": "2026-12-03T05:00:00Z",
    }
    rows = [
        first | turn(0, NOTICES),
        {"call_id": "batch"} | turn(1, "Hello.", "customer"),
        {"call_id": "batch", "account": ACCOUNT | {"do_not_call": True}}
        | turn(2, "Your balance is 5050.75."),
    ]
    for ordering in (rows, list(reversed(rows))):
        path.write_text("\n".join(map(json.dumps, ordering)), encoding="utf-8")
        batch = load(path)
        assert batch.calls[0].call.account is None
        result = engine.audit(batch.calls[0], default_policy)
        assert result.status is Verdict.INCOMPLETE
        assert [entry.code for entry in batch.dead_letters] == ["conflicting_call_metadata"]


def test_scheduled_tool_date_and_spoken_claim(tmp_path, default_policy):
    path = tmp_path / "call.json"
    scheduled = tool(4, name="schedule_payment")
    scheduled["arguments"]["scheduled_date"] = "2026-12-20"
    events = [
        turn(0, NOTICES),
        authority(1, account_id="private-acct"),
        turn(2, "Your balance is five thousand and fifty. Due date is 20/12/2026."),
        authority(
            3, "consent", account_id="private-acct", scope="schedule_payment", max_amount_paise=100
        ),
        scheduled,
    ]
    assert findings(run(path, default_policy, events)) == {"BALANCE_MISMATCH"}
    scheduled["arguments"]["scheduled_date"] = "2026-02-30"
    assert findings(run(path, default_policy, events)) == {"BALANCE_MISMATCH", "TOOL_AUTHORIZATION"}


def test_identical_unpositioned_events_cannot_prove_only_one_effect(tmp_path, default_policy):
    row = {"role": "agent", "text": NOTICES}
    result = run(tmp_path / "call.json", default_policy, [row, row])
    assert result.status is Verdict.INCOMPLETE
    assert any(issue.reason == "ambiguous_anonymous_retransmission" for issue in result.issues)


def test_csv_call_rows_and_bounded_quarantine(tmp_path, default_policy, monkeypatch):
    path = tmp_path / "calls.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        row = envelope([turn(0, NOTICES)])
        writer = csv.DictWriter(stream, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(
            {
                key: json.dumps(value) if isinstance(value, (dict, list, bool)) else value
                for key, value in row.items()
            }
        )
    batch = load(path)
    assert not batch.dead_letters
    assert engine.audit(batch.calls[0], default_policy).status is Verdict.CLEAN
    monkeypatch.setattr(ingestion, "MAX_BYTES", 30)
    batch = load(path)
    assert not batch.calls
    assert [entry.code for entry in batch.dead_letters] == ["invalid_input"]


def test_duplicate_json_keys_are_rejected_without_raw_data(tmp_path):
    path = tmp_path / "input.json"
    path.write_text('{"call_id":"private-id","call_id":"hidden-id"}', encoding="utf-8")
    batch = load(path)
    assert not batch.calls
    assert batch.dead_letters[0].model_dump() == {
        "record": 0,
        "code": "invalid_input",
        "call_ref": None,
    }
