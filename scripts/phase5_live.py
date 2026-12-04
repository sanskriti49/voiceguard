"""Exercise concurrent REST stream sessions against a disposable demo ledger."""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter

import httpx

from voiceguard.phase4_perf import workload
from voiceguard.processing import latency_summary


async def exercise(base_url: str, calls: int = 10) -> dict:
    inputs = [json.loads(line) for line in workload(calls).splitlines()]
    headers = {"X-API-Key": "voiceguard-local-demo"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=20) as client:
        empty = (await client.get("/calls", params={"limit": 1})).raise_for_status().json()
        if empty["total"]:
            raise ValueError("use a disposable empty demo ledger")

        async def run(index, call):
            stream = f"{index:032x}"
            start = {
                k: call[k]
                for k in ("call_id", "agent_id", "account", "started_at", "authority_complete")
            }
            start.update(type="start", stream=stream)
            began = perf_counter()
            reply = (await client.post("/ingest/turn", json=start)).raise_for_status().json()
            assert not reply["durable"]
            malformed = await client.post("/ingest/turn", json={"type": "event", "stream": stream})
            assert malformed.status_code == 422
            events = [{"kind": "turn", **ev} for ev in call["events"]]
            out_of_window = await client.post(
                "/ingest/turn", json={"type": "event", "stream": stream, "event": events[-1]}
            )
            assert out_of_window.status_code == 429
            for pos in range(0, len(events), 2):
                for event in reversed(events[pos : pos + 2]):
                    message = {"type": "event", "stream": stream, "event": event}
                    response = (
                        (await client.post("/ingest/turn", json=message)).raise_for_status().json()
                    )
                    assert not response["durable"]
                    if event["sequence"] == 1:
                        assert response["state"] == "buffered"
            finish = {"type": "finish", "stream": stream, "watermark": len(events) - 1}
            receipt = (await client.post("/ingest/turn", json=finish)).raise_for_status().json()
            assert receipt["durable"] and receipt["watermark"] == len(events) - 1
            commit_ms = (perf_counter() - began) * 1000
            replay = (await client.post("/ingest/turn", json=finish)).raise_for_status().json()
            assert replay == receipt
            late = await client.post(
                "/ingest/turn", json={"type": "event", "stream": stream, "event": events[-1]}
            )
            assert late.status_code == 409
            record = (
                (await client.get("/calls/" + receipt["result"]["id"])).raise_for_status().json()
            )
            assert len(record["events"]) == len(events)
            return len(events), commit_ms

        began = perf_counter()
        receipts = await asyncio.gather(*(run(i, case) for i, case in enumerate(inputs, 1)))
        elapsed = perf_counter() - began
        stats = (await client.get("/report")).raise_for_status().json()
        assert stats["counters"]["audited"] == len(inputs) and stats["queue_depth"] == 0
        return {
            "concurrent_sessions": len(inputs),
            "durable_events": sum(n for n, _ in receipts),
            "elapsed_s": elapsed,
            "session_to_commit_ms": latency_summary([ms for _, ms in receipts]),
            "malformed_rejected": len(inputs),
            "reorder_backpressure_rejected": len(inputs),
            "late_events_rejected": len(inputs),
            "duplicate_finish_receipts": len(inputs),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--calls", type=int, default=10, choices=range(1, 129), metavar="1-128")
    args = parser.parse_args()
    result = asyncio.run(exercise(args.url, args.calls))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
