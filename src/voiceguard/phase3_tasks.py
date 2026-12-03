"""Reproducible offline demo, development evaluation, and paced capacity benchmark."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from fastapi.testclient import TestClient

from .audit import phrase_spans
from .cli import select_policy
from .config import Principal, ServiceConfig
from .corpus import Example, examples
from .hybrid import CpuAudit
from .ingest import canonical, load_bytes
from .learning import Model, evaluate, public_data, train
from .phase3_data import dataset
from .processing import Settings, process
from .scenarios import NOTICE, call, turn
from .service import create_app
from .store import Store


def candidates(*, comparison: bool) -> tuple[Model, Model | None, dict[str, Any]]:
    development, sealed = dataset()
    benign = [
        Example("train", "public-bitext", "customer", "", row["text"], None)
        for row in public_data(Path("data/public_samples.jsonl"))
        if row["source"].startswith("bitext/")
    ]
    after = train([*development, *benign], revision=3)
    before = train([*examples(), *benign]) if comparison else None
    report = {
        "candidate": evaluate(after, sealed),
        "candidate_model": after.version,
        "fitting_families": len({row.family for row in development}),
        "final_families": len({row.family for row in sealed}),
    }
    if before:
        report |= {
            "baseline": evaluate(before, sealed),
            "baseline_model": before.version,
            "legacy_candidate": evaluate(after, examples()),
        }
    return after, before, report


def demo(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    model, _, evaluation = candidates(comparison=False)
    model_path = output / "model.json"
    model.save(model_path)
    configuration = ServiceConfig(
        database=str(output / f"audit-{model.version[:10]}.sqlite3"),
        model=str(model_path),
        principals=[
            Principal.model_validate({"name": "offline-operator", "key": "offline-demo-key"})
        ],
    )
    header = {"x-api-key": "offline-demo-key"}
    with TestClient(create_app(configuration, select_policy(None))) as client:
        response = client.get("/sample", headers=header)
        response.raise_for_status()
        audit = client.post("/ingest", headers=header, json=response.json())
        audit.raise_for_status()
        receipt = audit.json()
        detail = client.get("/calls/" + receipt["items"][0]["id"], headers=header)
        detail.raise_for_status()
        investigation = detail.json()
        if investigation["findings"] and not investigation["review_history"]:
            reply = client.post(
                "/reviews",
                headers=header,
                json={
                    "finding": investigation["findings"][0]["id"],
                    "decision": "confirm",
                    "note": "review confirmed the audit",
                },
            )
            reply.raise_for_status()
        sample = response.json()
        stream = "e" * 32
        with client.websocket_connect("/ws/stream", headers=header) as ws:
            ws.send_json(
                {
                    "type": "start",
                    "stream": stream,
                    "call_id": "offline-live-demo",
                    **{
                        field: sample[field]
                        for field in ("account", "authority_complete", "started_at", "agent_id")
                    },
                }
            )
            state = ws.receive_json()
            if not state["durable"]:
                for index in [1, 0, *range(2, len(sample["events"]))]:
                    ws.send_json(
                        {
                            "type": "event",
                            "stream": stream,
                            "event": {"kind": "turn", **sample["events"][index]},
                        }
                    )
                    assert "error" not in ws.receive_json()
                ws.send_json(
                    {"type": "finish", "stream": stream, "watermark": len(sample["events"]) - 1}
                )
                state = ws.receive_json()
            assert state["durable"]
        report = client.get("/report", headers=header)
        report.raise_for_status()
        results = {
            "audit": receipt,
            "live": state,
            "model_evaluation": evaluation,
            "audited": report.json()["audited"],
        }
    (output / "demo.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return results


VOICES = (
    ("customer", "Could we discuss available options next week?"),
    ("agent", "I can help you compare options."),
    ("customer", "Haan, main samajh gaya."),
    ("agent", "मैं आपको विकल्प समझा सकती हूँ।"),
    ("agent", "Please call when you have time."),
)


def workload(n: int, *, distinct: bool) -> bytes:
    rows = []
    for i in range(n):
        events = [
            turn("agent", NOTICE),
            turn("customer", "Please stop calling." if i % 3 == 1 else "I can talk."),
        ]
        if i % 3 == 1:
            events.append(turn("agent", "Please pay today."))
        for j in range(40 - len(events)):
            role, text = VOICES[(i + j) % len(VOICES)]
            if distinct:
                text += f" This is exercise {i} item {j}."
            events.append(turn(role, text))
        rows.append(canonical(call("benchmark-" + str(i), events, agent_id="benchmark")))
    return ("\n".join(rows) + "\n").encode()


async def paced(
    database: Path,
    raw: bytes,
    model: Model,
    *,
    rate: float = 463.0,
    cache: int,
) -> dict[str, Any]:
    policy = select_policy(None)
    model.cache_size = cache
    # Each arm starts with a fresh model cache, an empty ledger and equivalent input.
    fresh = Model(model.artifact, cache_size=cache)
    start = perf_counter()
    store = Store(database)
    try:
        batch = load_bytes(raw, ".jsonl")
        result = await process(
            batch,
            store,
            CpuAudit(policy, fresh, trace_monitors=True),
            Settings(workers=2, capacity=8, calls_per_second=rate / 40),
        )
    finally:
        store.close()
    elapsed = perf_counter() - start
    return {
        "calls": len(result.results),
        "turns_per_s": len(result.results) * 40 / elapsed,
        "offered_turns_per_s": rate,
        "p50_ms": result.latency_ms["p50"],
        "p95_ms": result.latency_ms["p95"],
        "p99_ms": result.latency_ms["p99"],
        "failures": result.attempts_failed,
        "queue_peak": result.queue_peak,
        "incomplete": sum(not item.complete for item in result.results),
        "cache_entries": len(fresh._cache),
        "elapsed_s": elapsed,
    }


def threat_profile() -> dict[str, Any]:
    rule = next(r for r in select_policy(None).rules if r.model.id == "THREAT")
    samples = ["i will" + " " * 8000 + suffix for suffix in ("send a letter", "send the police")]
    samples.extend(("police bhej" + "a" * 8000, "i never said i will arrest you"))
    cases = [(pattern, text) for pattern in rule.patterns + rule.exclusions for text in samples]
    timings = {}
    for label in ("phase2_regex", "phase3_bounded"):
        start = perf_counter()
        for _ in range(128):
            for pattern, sample in cases:
                prior = (
                    [match.span() for match in pattern.finditer(sample, timeout=0.1)]
                    if label == "phase2_regex"
                    else phrase_spans(rule, pattern, sample)
                )
                if label == "phase2_regex" and prior != phrase_spans(rule, pattern, sample):
                    raise RuntimeError("threat span mismatch")
        timings[label + "_seconds"] = perf_counter() - start
    return timings | {
        "cases": len(cases),
        "passes": 128,
        "notes": "The phase2 arm also compares every span against phase3. Timings are diagnostic and are not a like-for-like speed comparison.",
    }


def bench(output: Path, count: int) -> dict[str, Any]:
    model, baseline, evaluations = candidates(comparison=True)
    assert baseline is not None

    async def run(folder: Path) -> dict[str, Any]:
        corpus = workload(count, distinct=False)
        distinct = workload(count, distinct=True)
        measurements = {}
        for label, selected, blob, size in (
            ("phase2_model_uncached", baseline, corpus, 0),
            ("phase3_model_uncached", model, corpus, 0),
            ("phase3_repeated_cached", model, corpus, 2048),
            ("phase3_distinct_cached", model, distinct, 2048),
        ):
            measurements[label] = await paced(folder / f"{label}.db", blob, selected, cache=size)
        measurements["phase3_repeated_capacity"] = await paced(
            folder / "capacity.db", corpus, model, rate=0, cache=2048
        )
        return measurements

    with TemporaryDirectory() as directory:
        throughput = asyncio.run(run(Path(directory)))
    report = {
        "ml": evaluations,
        "throughput": throughput,
        "threat_profile": threat_profile(),
        "notes": "Same 40-turn calls and settings across the three repeated arms. "
        "Distinct arm changes each filler turn. Latency is offer to commit. "
        "End-to-end throughput includes temporary ledger creation and ingestion.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
