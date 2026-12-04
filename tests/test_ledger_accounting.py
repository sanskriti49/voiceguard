"""Receipt counters reconcile in record units without counting diagnostics as rejections."""

import asyncio

from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import canonical, load_bytes
from voiceguard.processing import Settings, process
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.store import Store


def test_issue_diagnostics_are_not_rejected_records(default_policy, tmp_path):
    accepted = call("accepted", [turn("agent", NOTICE), turn("customer", "Hello.")])
    accepted["events"][0]["event_id"] = "e1"
    conflicting = {
        "call_id": "accepted",
        "events": [
            {"event_id": "e1", "role": "agent", "text": "changed", "sequence": 0},
            {"role": "robot", "text": "?"},
        ],
    }
    blob = "\n".join([canonical(accepted), canonical(conflicting), "{not json", ""])
    batch = load_bytes(blob.encode(), ".jsonl")
    assert len(batch.calls) == 1
    assert {d.code for d in batch.dead_letters} >= {"conflicting_duplicate", "invalid_record"}

    store = Store(tmp_path / "ledger.db")
    try:
        for replay in range(2):
            report = asyncio.run(process(batch, store, CpuAudit(default_policy), Settings()))
            counts = report.counters
            # One accepted call and one unparseable line per receipt.
            assert counts["rejected"] == replay + 1
            assert counts["received"] == 2 * (replay + 1)
            assert counts["received"] == (
                counts["rejected"]
                + counts["duplicate"]
                + counts["pending"]
                + counts["audited"]
                + counts["dead_lettered"]
            )
        assert counts["audited"] == 1 and counts["duplicate"] == 1
    finally:
        store.close()
