"""A consent grant bounds the total amount drawn, in batch and streaming alike."""

import json
from dataclasses import asdict

import pytest

from voiceguard.audit import audit
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.streaming import LiveCall, Start

VERIFIED = {"kind": "authority", "action": "verification", "account_id": "fixture", "granted": True}


def consent(cap: int) -> dict[str, object]:
    return {
        "kind": "authority",
        "action": "consent",
        "account_id": "fixture",
        "granted": True,
        "scope": "charge_payment",
        "max_amount_paise": cap,
    }


def charge(amount: int, key: str) -> dict[str, object]:
    return {
        "kind": "tool",
        "name": "charge_payment",
        "arguments": {"account_id": "fixture", "amount_paise": amount},
        "idempotency_key": key,
    }


CASES = [
    # (events after the opening, expected CHARGE_CONSENT reasons)
    ([consent(5000), charge(5000, "a")], []),
    ([consent(5000), charge(2500, "a"), charge(2500, "b")], []),
    ([consent(5000), charge(5000, "a"), charge(5000, "b")], ["consent_amount_exceeded"]),
    ([consent(5000), charge(3000, "a"), charge(3000, "b")], ["consent_amount_exceeded"]),
    # A retried invocation under the same idempotency key draws once.
    ([consent(5000), charge(5000, "a"), charge(5000, "a")], []),
    # A fresh grant opens a fresh budget.
    ([consent(5000), charge(5000, "a"), consent(5000), charge(5000, "b")], []),
    (
        [consent(5000)] + [charge(5000, f"k{i}") for i in range(4)],
        ["consent_amount_exceeded"] * 3,
    ),
]


def record(tail: list[dict[str, object]]) -> dict[str, object]:
    return call("budget", [turn("agent", NOTICE), turn("customer", "Hello."), VERIFIED, *tail])


def reasons(findings: list[tuple[str, str]]) -> list[str]:
    return sorted(reason for rule, reason in findings if rule == "CHARGE_CONSENT")


@pytest.mark.parametrize(("tail", "expected"), CASES)
def test_consent_cap_is_cumulative_in_batch_and_stream(default_policy, tail, expected):
    item = load_bytes(canonical(record(tail)).encode(), ".jsonl").calls[0]
    batch = audit(item, default_policy)
    found = [(f.rule_id, e.reason) for f in batch.findings for e in f.evidence]
    assert reasons(found) == expected

    cpu = CpuAudit(default_policy)
    c = item.call
    live = LiveCall(
        Start(
            type="start",
            stream="b" * 32,
            call_id=c.call_id,
            account=c.account,
            started_at=c.started_at,
            authority_complete=True,
        ),
        cpu,
        12,
    )
    for event in c.events:
        live.offer(event)
    _, work = live.finish(live.watermark)
    streamed = [(s.rule_id, s.evidence.reason) for s in work.result().findings]
    assert reasons(streamed) == expected
    assert cpu(item).result().status == work.result().status


def test_consent_budget_state_serializes(default_policy):
    item = load_bytes(canonical(record(CASES[2][0])).encode(), ".jsonl").calls[0]
    cpu = CpuAudit(default_policy)
    c = item.call
    live = LiveCall(
        Start(type="start", stream="c" * 32, call_id=c.call_id, account=c.account),
        cpu,
        12,
    )
    for event in c.events:
        live.offer(event)
    checkpoint = live.monitor_checkpoint()
    assert checkpoint["CHARGE_CONSENT"]["consent_used"] == 10000
    for slot in live.slots:
        json.dumps(asdict(slot.base.state))
