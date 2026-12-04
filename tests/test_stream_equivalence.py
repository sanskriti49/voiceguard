"""Differential check: incremental streaming reproduces the batch verdict on varied calls."""

from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.phase4_perf import workload
from voiceguard.scenarios import cases
from voiceguard.streaming import LiveCall, Start


def signature(result):
    return result.status, frozenset(
        (f.rule_id, f.evidence.event_ref, f.evidence.reason, f.confirmed) for f in result.findings
    )


def test_stream_matches_batch_on_synthetic_load_and_policy_catalog(default_policy):
    rows = workload(60).decode().splitlines() + [canonical(raw) for raw, _ in cases()]
    batch = load_bytes(("\n".join(rows) + "\n").encode(), ".jsonl")
    cpu = CpuAudit(default_policy)
    compared = 0
    for item in batch.calls:
        call = item.call
        if not item.ordered or call.complete is not True:
            continue
        live = LiveCall(
            Start(
                type="start",
                stream="d" * 32,
                call_id=call.call_id,
                account=call.account,
                agent_id=call.agent_id,
                timezone=call.timezone,
                started_at=call.started_at,
                authority_complete=bool(call.authority_complete),
                first_sequence=call.events[0].sequence or 0,
            ),
            cpu,
            12,
        )
        for event in call.events:
            live.offer(event)
        _, work = live.finish(live.watermark)
        assert signature(work.result()) == signature(cpu(item).result()), call.call_id
        compared += 1
    assert compared >= 70
