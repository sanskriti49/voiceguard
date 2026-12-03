"""Train, evaluate the catalog and persist a complete offline demo."""

import asyncio
import json
from pathlib import Path

from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load
from voiceguard.learning import Model, prepare
from voiceguard.processing import Settings, process
from voiceguard.scenarios import cases
from voiceguard.store import Store, coordinator

ROOT = Path(__file__).resolve().parents[1]


async def run() -> None:
    output = ROOT / "reports/phase2"
    card = prepare(output)
    corpus = cases()
    evaluation_file = output / "audit_cases.jsonl"
    evaluation_file.write_text(
        "".join(json.dumps(call, ensure_ascii=True) + "\n" for call, _ in corpus),
        encoding="utf-8",
    )
    policy = select_policy(ROOT / "policies/default.yaml")
    model = Model.load(output / "model.json")
    cpu = CpuAudit(policy, model)
    database = output / f"audit-{model.version[:12]}.sqlite3"
    with coordinator(database):
        store = Store(database)
        try:
            evaluation = await process(load(evaluation_file), store, cpu, Settings())
            sample = await process(load(ROOT / "data/sample_calls.jsonl"), store, cpu, Settings())
        finally:
            store.close()
    measurements = {}
    for rule in [r.model.id for r in policy.rules]:
        expected = [rule in labels for _, labels in corpus]
        observed = [
            any(f.rule_id == rule and f.confirmed for f in item.findings)
            for item in evaluation.results
        ]
        tp = sum(a and b for a, b in zip(expected, observed, strict=True))
        fp = sum(not a and b for a, b in zip(expected, observed, strict=True))
        fn = sum(a and not b for a, b in zip(expected, observed, strict=True))
        measurements[rule] = {"tp": tp, "fp": fp, "fn": fn}
    report = {
        "model": card,
        "synthetic_call_evaluation": measurements,
        "synthetic_call_count": len(corpus),
        "synthetic_calls_with_contextual_findings": sum(
            any("tier1" in f.sources for f in r.findings) for r in evaluation.results
        ),
        "synthetic_calls_needing_review": sum(not r.complete for r in evaluation.results),
        "demo_statuses": [str(r.status) for r in sample.results],
        "ledger": sample.counters,
    }
    (ROOT / "reports/phase2_evaluation.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "model_sha256": card["model_sha256"],
                "ledger": sample.counters,
                "demo_statuses": report["demo_statuses"],
                "evaluation_cases": len(corpus),
                "report": "reports/phase2_evaluation.json",
            },
            indent=2,
        )
    )
    if sample.counters["pending"] or sample.counters["dead_lettered"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(run())
