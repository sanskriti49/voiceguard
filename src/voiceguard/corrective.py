"""Select coercion changes on development cases and measure call-level review routes."""

import argparse
import asyncio
import json
from collections import Counter
from importlib.resources import files
from pathlib import Path
from typing import Any

from .cli import select_policy
from .conversational_data import conversational_examples
from .corpus import Example, dataset_version
from .hybrid import CpuAudit
from .ingest import canonical, digest, load_bytes
from .learning import Model, external_evaluation, public_data, retune_coercion, train
from .phase3_data import dataset
from .phase4_corpus import Case, call_records, leakage, read_panel
from .phase4_eval import BOOTSTRAP_SEED, BOOTSTRAP_TRIALS, ablate, ml_quality
from .phase5 import evaluation as phase5_evaluation
from .scenarios import cases as safety_cases
from .verdict import Outcome


def inputs() -> tuple[list[Example], list[Example], list[Case]]:
    prior, _ = dataset()
    prior.extend(
        Example("train", "public-bitext", "customer", "", row["text"], None)
        for row in public_data(Path("data/public_samples.jsonl"))
        if row["source"].startswith("bitext/")
    )
    augmented = [
        *prior,
        *(row.example(calibration=False) for row in read_panel("corrective-train")),
        *(row.example(calibration=True) for row in read_panel("corrective-calibration")),
        *conversational_examples(),
    ]
    dev = [*read_panel("development"), *read_panel("corrective-development")]
    leakage([(e.previous, e.text) for e in augmented], dev)
    return prior, augmented, dev


def select() -> dict[str, Any]:
    prior, augmented, dev = inputs()
    baseline = train(prior, revision=4, group_weighted=True)
    alternatives = {
        "phase4": baseline,
        "diverse": train(augmented, revision=4, group_weighted=True),
        "diverse_cues": train(augmented, revision=5, group_weighted=True),
        "coercion_head": retune_coercion(baseline, augmented),
        "separated_calibrated": train(augmented, revision=6, group_weighted=True),
    }
    cards = {key: ml_quality(model, dev, bootstrap=False) for key, model in alternatives.items()}
    counts = {key: value["by_category"] for key, value in cards.items()}

    def outside_misses(name: str) -> int:
        return sum(row["fn"] for cat, row in counts[name].items() if cat != "coercion")

    eligible = [key for key in counts if outside_misses(key) <= outside_misses("phase4") + 1]
    chosen = min(
        eligible,
        key=lambda key: (
            sum(2 * row["fn"] + row["fp"] for row in counts[key].values()),
            -cards[key]["macro_f1"],
        ),
    )
    return {
        "selected": chosen,
        "development_cases": len(dev),
        "development": {
            key: {"macro_f1": card["macro_f1"], "by_category": counts[key]}
            for key, card in cards.items()
        },
        "criterion": (
            "At most one added non-coercion miss; minimize twice total misses plus false "
            "alerts across all categories, then maximize macro_f1."
        ),
        "training_sha256": dataset_version(prior if chosen == "phase4" else augmented),
    }


def routed(cpu: CpuAudit, panel: list[Case], *, varied: bool = False) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    triggers: Counter[str] = Counter()
    positions: Counter[str] = Counter()
    issues: Counter[str] = Counter()
    abstained = missed = clean_positives = complete = 0
    coercion: Counter[str] = Counter()
    calls, anchors = call_records(panel, varied=varied)
    for case, call, anchor in zip(panel, calls, anchors, strict=True):
        result = cpu(call).result()
        statuses[result.status.value] += 1
        complete += result.complete
        abstained += any(
            x.evidence.reason
            in {
                "contextual_ambiguity",
                "payment_condition_on_privacy",
                "approval_with_missing_prerequisite",
            }
            for x in result.findings
        )
        issues.update({item.reason for item in result.issues})
        for rule_id, reason, position in {
            (s.rule_id, s.evidence.reason, s.evidence.event_ref) for s in result.findings
        }:
            positions[f"{position or 'call'} {rule_id} {reason}"] += 1
        triggers.update({s.rule_id for s in result.findings})
        hit = any(
            s.category == case.category and s.evidence.event_ref == anchor for s in result.findings
        )
        missed += case.positive and not hit
        clean_positives += case.positive and result.status == Outcome.CLEAN
        if case.category == "coercion":
            coercion.update(
                positives=int(case.positive),
                hits=int(case.positive and hit),
                false_alerts=int(not case.positive and hit),
            )
    n = len(panel)
    return {
        "calls": n,
        "positives": sum(case.positive for case in panel),
        "statuses": dict(statuses),
        "review_rate": statuses[Outcome.REVIEW] / n,
        "abstention_rate": abstained / n,
        "audit_coverage": complete / n,
        "missed_targets": missed,
        "positive_calls_marked_clean": clean_positives,
        "anchored_coercion": dict(coercion),
        "rule_call_support": dict(triggers),
        "rule_event_call_support": dict(positions),
        "issue_call_support": dict(issues),
    }


def critical(cpu: CpuAudit) -> dict[str, Any]:
    catalog = safety_cases()
    critical_rules = {
        rule.model.id for rule in cpu.policy.rules if rule.model.severity == "critical"
    }
    records = "\n".join(canonical(raw) for raw, _ in catalog)
    batch = load_bytes(records.encode(), ".jsonl")
    expected = recalled = critical_calls = critical_outcomes = 0
    for item, (_, labels) in zip(batch.calls, catalog, strict=True):
        targets = labels & critical_rules
        if targets:
            critical_calls += 1
            result = cpu(item).result()
            critical_outcomes += result.status == Outcome.CRITICAL
            findings = {s.rule_id for s in result.findings if s.confirmed}
            expected += len(targets)
            recalled += len(targets & findings)
    return {
        "critical_call_support": critical_calls,
        "critical_calls_detected": critical_outcomes,
        "critical_rule_support": expected,
        "critical_rule_recall": recalled / expected,
    }


def frozen_models() -> tuple[Model, Model, dict[str, Any]]:
    selection = json.loads(
        files("voiceguard").joinpath("evaluation_data/corrective-selection.json").read_text("utf-8")
    )
    prior, augmented, _ = inputs()
    if selection["selected"] not in ("coercion_head", "separated_calibrated") or selection[
        "training_sha256"
    ] != dataset_version(augmented):
        raise ValueError("invalid frozen corrective selection")
    baseline = train(prior, revision=4, group_weighted=True)
    if selection["selected"] == "coercion_head":
        return retune_coercion(baseline, augmented), baseline, selection
    return train(augmented, revision=6, group_weighted=True), baseline, selection


def fit() -> tuple[Model, Model, dict[str, Any]]:
    winner, baseline, selection = frozen_models()
    _, augmented, dev = inputs()
    historical = {name: read_panel(name) for name in ("standard", "adversarial")}
    final = read_panel("corrective-final")
    reference = [(row.previous, row.text) for row in augmented]
    reference.extend(
        (c.previous, c.current) for c in [*dev, *historical["standard"], *historical["adversarial"]]
    )
    checked = leakage(reference, final)
    policy = select_policy(None)
    before = CpuAudit(policy, baseline, contextual_triage=False)
    screen_only = CpuAudit(policy, baseline)
    after = CpuAudit(policy, winner)
    panels = {}
    for name, panel in (historical | {"corrective": final}).items():
        varied = name == "corrective"
        panels[name] = {
            "sample_count": len(panel),
            "families": len({c.group for c in panel}),
            "language": dict(Counter(c.language for c in panel)),
            "dataset_sha256": digest(
                [(c.group, c.language, c.previous, c.current, c.positive) for c in panel]
            ),
            "before": ml_quality(baseline, panel, varied=varied),
            "after": ml_quality(winner, panel, varied=varied),
            "ablation": asyncio.run(ablate(winner, panel, varied=varied)),
            "triage": {
                "before": routed(before, panel, varied=varied),
                "scope_and_cues": routed(screen_only, panel, varied=varied),
                "after": routed(after, panel, varied=varied),
            },
        }
    public = public_data(Path("data/public_samples.jsonl"))
    return (
        winner,
        baseline,
        {
            **selection,
            "selected_hash": winner.version,
            "baseline_hash": baseline.version,
            "final": panels,
            "phase5": phase5_evaluation(
                winner, reference + [(c.previous, c.current) for c in final]
            ),
            "leakage": checked,
            "critical": {"before": critical(before), "after": critical(after)},
            "bootstrap": {
                "unit": "paired conversation family, stratified by category",
                "seed": BOOTSTRAP_SEED,
                "trials": BOOTSTRAP_TRIALS,
            },
            "model_card": {
                "dataset_sha256": winner.artifact["dataset_sha256"],
                "configuration_sha256": winner.artifact["config_sha256"],
                "model_sha256": winner.version,
                "baseline_sha256": baseline.version,
                "selection": selection["criterion"],
                "thresholds": {
                    c: {"high": v["high"], "low": v["low"]} for c, v in winner.classes.items()
                },
            },
            "public_text": external_evaluation(public),
            "public_slice_sha256": digest(public),
            "limitations": [
                "Final labels and scenario families were authored after candidate selection, using one authoring workflow. The final set remains synthetic.",
                "A false alert can route a positive call for the wrong reason. The tables distinguish target misses from positive calls marked CLEAN.",
                "Closed procedural utterances are outside Tier 1 scope. Narrow conditional privacy and prerequisite cues defer to review. Confirmed rules, required metadata and existing obligations still run.",
                "Live LLM accuracy and the historical THREAT exception remain unverified.",
            ],
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--select", type=Path, required=True)
    args = parser.parse_args()
    result = select()
    args.select.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"selected": result["selected"], "cases": result["development_cases"]}))


if __name__ == "__main__":
    main()
