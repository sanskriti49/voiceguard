"""Development diagnostics and matched evaluation of the review workflow."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .cli import select_policy
from .hybrid import CpuAudit
from .ingest import Batch, canonical, digest, load_bytes
from .learning import Model
from .operations import review_queue
from .phase4_corpus import Case, call_records, leakage, read_panel
from .phase4_eval import ablate, ml_quality, point, replies
from .processing import Settings, process
from .scenarios import cases as safety_cases
from .store import Store


def threshold_diagnostics(model: Model) -> dict[str, Any]:
    panel = read_panel("phase5-development")
    items, anchors = call_records(panel, varied=True)
    predictions = replies(model, items, anchors)
    examples = [
        (case.positive, next(p for p in row if p.category == "coercion"))
        for case, row in zip(panel, predictions, strict=True)
        if case.category == "coercion"
    ]
    return {
        "panel_size": len(panel),
        "model": ml_quality(model, panel, bootstrap=False, varied=True),
        "coercion_sensitivity": {
            str(scale): point(
                [label for label, _ in examples],
                [pred.probability >= min(1.0, pred.high * scale) for _, pred in examples],
            )
            for scale in (0.8, 1.0, 1.2, 1.4)
        },
        "decision": "Preserve the fitted head and ambiguity band. Score-only changes cannot adjudicate a finding.",
    }


async def workload(model: Model, panel: list[Case], *, mixed: bool = False) -> dict[str, int]:
    calls, _ = call_records(panel, varied=True)
    if mixed:
        fixture = "\n".join(canonical(row) for row, _ in safety_cases())
        calls.extend(load_bytes(fixture.encode(), ".jsonl").calls)
    with TemporaryDirectory() as directory:
        store = Store(Path(directory) / "work.db")
        try:
            report = await process(
                Batch("evaluation", calls), store, CpuAudit(select_policy(None), model), Settings()
            )
            prior_findings = store.conn.execute("SELECT count(*) FROM findings").fetchone()[0]
            prior_calls = store.conn.execute(
                "SELECT count(DISTINCT job_id) FROM findings"
            ).fetchone()[0]
            automatic = sum(
                f.confirmed and f.severity != "critical"
                for result in report.results
                for f in result.findings
            )
            queued = review_queue(store, limit=0, offset=0)
            return {
                "calls": len(calls),
                "before_finding_rows": prior_findings,
                "before_calls": prior_calls,
                "queued_calls": queued["total"],
                "automatically_recorded_noncritical_findings": automatic,
                "human_decisions_outstanding": prior_findings - automatic,
                "incomplete_calls": sum(not r.complete for r in report.results),
            }
        finally:
            store.close()


def evaluation(model: Model, reference: list[tuple[str, str]]) -> dict[str, Any]:
    dev = read_panel("phase5-development")
    fresh = read_panel("phase5-final")
    checked = leakage(reference + [(x.previous, x.current) for x in dev], fresh)
    return {
        "development": threshold_diagnostics(model),
        "fresh": {
            "dataset_sha256": digest([(x.group, x.current, x.positive) for x in fresh]),
            "calls": len(fresh),
            "model": ml_quality(model, fresh, varied=True),
            "ablation": asyncio.run(ablate(model, fresh, varied=True)),
            "workload": asyncio.run(workload(model, fresh)),
            "leakage": checked,
        },
        "historical_workload": asyncio.run(workload(model, read_panel("corrective-final"))),
        "mixed_workload": asyncio.run(workload(model, fresh, mixed=True)),
    }
