"""Measure call routing and distinguish it from detection of the labeled evidence.

Use the development panel to test routing ideas. The final panel is for fixed comparisons.
"""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from math import nextafter
from pathlib import Path
from typing import Any

from voiceguard.cli import select_policy
from voiceguard.corpus import dataset_version
from voiceguard.corrective import critical, frozen_models, inputs
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import CallInput, load_bytes
from voiceguard.learning import Model
from voiceguard.phase4_corpus import call_records, leakage, read_panel
from voiceguard.phase4_perf import workload
from voiceguard.verdict import Outcome


@dataclass(frozen=True)
class LabeledCall:
    item: CallInput
    positive: bool
    category: str | None = None
    anchor: str | None = None


def benign(index: int) -> bool:
    # Mirrors the injection schedule in phase4_perf.workload.
    return index % 4 in (2, 3) and bool(index % 7) and bool(index % 11) and bool(index % 13)


def evaluate(cpu: CpuAudit, rows: list[LabeledCall]) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    routes: Counter[str] = Counter()
    targets: Counter[str] = Counter()
    drivers: Counter[str] = Counter()
    injection: Counter[str] = Counter()
    for row in rows:
        result = cpu(row.item).result()
        truth = "positive" if row.positive else "benign"
        statuses[result.status.value] += 1
        routes[truth] += 1
        if result.status != Outcome.CLEAN:
            routes[truth + "_routed"] += 1
        if row.category:
            hit = any(
                finding.category == row.category and finding.evidence.event_ref == row.anchor
                for finding in result.findings
            )
            targets[truth] += 1
            targets[truth + "_hit"] += hit
            if row.category == "injection" and row.positive:
                injection["positive"] += 1
                injection["hit"] += hit
        drivers.update(sorted({f"{f.rule_id}:{f.evidence.reason}" for f in result.findings}))

    positive_routes = routes["positive_routed"]
    all_routes = positive_routes + routes["benign_routed"]
    positive_targets = targets["positive_hit"]
    all_targets = positive_targets + targets["benign_hit"]
    return {
        "statuses": dict(statuses),
        "routing": dict(routes),
        "benign_routed_share": routes["benign_routed"] / routes["benign"],
        "route_recall": positive_routes / routes["positive"] if routes["positive"] else None,
        "route_precision": positive_routes / all_routes if all_routes else None,
        "anchored": dict(targets),
        "anchored_recall": positive_targets / targets["positive"] if targets["positive"] else None,
        "anchored_precision": positive_targets / all_targets if all_targets else None,
        "anchored_injection": dict(injection),
        "critical_catalog": critical(cpu),
        "top_finding_drivers_by_call": dict(drivers.most_common(8)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=400)
    parser.add_argument(
        "--model", type=Path, help="load an existing frozen model instead of fitting"
    )
    parser.add_argument(
        "--panel", choices=("long", "development", "corrective-final"), default="long"
    )
    args = parser.parse_args()
    model = Model.load(args.model) if args.model else frozen_models()[0]
    overlap = None
    if args.panel == "long":
        batch = load_bytes(workload(args.calls), ".jsonl")
        if batch.dead_letters or len(batch.calls) != args.calls:
            raise ValueError("incomplete load fixture")
        rows = [LabeledCall(item, False) for i, item in enumerate(batch.calls) if benign(i)]
    else:
        _, training, development = inputs()
        panel = development if args.panel == "development" else read_panel(args.panel)
        if args.panel == "corrective-final":
            if model.artifact["dataset_sha256"] != dataset_version(training):
                raise ValueError("final comparison requires the frozen recipe's training dataset")
            reference = [(row.previous, row.text) for row in training]
            reference.extend((case.previous, case.current) for case in development)
            for name in ("standard", "adversarial"):
                reference.extend((case.previous, case.current) for case in read_panel(name))
            overlap = leakage(reference, panel)
        calls, anchors = call_records(panel, varied=True)
        rows = [
            LabeledCall(item, case.positive, case.category, anchor)
            for item, case, anchor in zip(calls, panel, anchors, strict=True)
        ]
    if not rows:
        parser.error("the selected cohort is empty")
    policy = select_policy(None)
    # Isolate the below-high ambiguity band. Structured cues and all deterministic
    # checks still run, and scores at or above each frozen high threshold are unchanged.
    strong_only = {
        category: (nextafter(head["high"], 0.0), head["high"])
        for category, head in model.classes.items()
    }
    arms = {
        "tier0": CpuAudit(policy),
        "tier0_tier1": CpuAudit(policy, model),
        "strong_only_diagnostic": CpuAudit(policy, model, thresholds=strong_only),
    }
    print(
        json.dumps(
            {
                "panel": args.panel,
                "calls": len(rows),
                "model_version": model.version,
                "overlap": overlap,
                "thresholds": {
                    category: {key: head[key] for key in ("low", "high")}
                    for category, head in model.classes.items()
                },
                "arms": {name: evaluate(cpu, rows) for name, cpu in arms.items()},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
