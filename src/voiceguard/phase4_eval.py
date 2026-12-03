"""Development-selected models and paired-family evaluation."""

import asyncio
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

import numpy as np

from .cli import select_policy
from .corpus import CATEGORIES, Example
from .hybrid import CpuAudit, with_judge
from .ingest import CallInput, digest
from .judge import MockJudge
from .learning import Model, Prediction, external_evaluation, metrics, public_data, train
from .models import Turn
from .normalize import normalize
from .phase3_data import dataset
from .phase4_corpus import Case, call_records, leakage, read_panel
from .verdict import Outcome

BOOTSTRAP_SEED = 48271
BOOTSTRAP_TRIALS = 600


def replies(model: Model, calls: list[CallInput], anchors: list[str]) -> list[list[Prediction]]:
    rows: list[tuple[str, str, str]] = []
    for item, anchor in zip(calls, anchors, strict=True):
        prior: list[str] = []
        for i, event in enumerate(item.call.events, 1):
            if not isinstance(event, Turn):
                continue
            spoken = normalize(event.text).text
            if f"event-{i}" == anchor:
                rows.append((event.role, " ".join(prior[-2:]), spoken))
                break
            prior.append(event.role + " " + spoken)
    if len(calls) != len(rows):
        raise ValueError("evaluation turn missing")
    return model.predict_prepared(rows)


def point(truth: list[bool], chosen: list[bool]) -> dict[str, int | float]:
    tp = sum(y and h for y, h in zip(truth, chosen, strict=True))
    fp = sum(not y and h for y, h in zip(truth, chosen, strict=True))
    fn = sum(y and not h for y, h in zip(truth, chosen, strict=True))
    return {
        "samples": len(truth),
        "positives": sum(truth),
        "negatives": len(truth) - sum(truth),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": len(truth) - tp - fp - fn,
        "precision": tp / max(tp + fp, 1),
        "recall": tp / max(tp + fn, 1),
        "f1": 2 * tp / max(2 * tp + fp + fn, 1),
        "false_negative_rate": fn / max(tp + fn, 1),
    }


def summary(
    cases: list[Case], predictions: list[bool], *, bootstrap: bool = True
) -> dict[str, Any]:
    grouped: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    cluster: dict[str, dict[str, list[tuple[bool, bool]]]] = defaultdict(lambda: defaultdict(list))
    for case, predicted in zip(cases, predictions, strict=True):
        grouped[case.category].append((case.positive, predicted))
        cluster[case.category][case.group].append((case.positive, predicted))
    by_category = {
        c: point([y for y, _ in pair], [h for _, h in pair]) for c, pair in grouped.items()
    }
    result = point([case.positive for case in cases], predictions)
    result["macro_f1"] = mean(row["f1"] for row in by_category.values())
    output: dict[str, Any] = dict(result) | {"by_category": by_category}
    if bootstrap:
        rng = random.Random(BOOTSTRAP_SEED)
        intervals: dict[str, list[float]] = defaultdict(list)
        strata = {key: list(value.values()) for key, value in cluster.items()}
        for _ in range(BOOTSTRAP_TRIALS):
            scores = []
            wider_truth = []
            wider_guesses = []
            for key, families in strata.items():
                draws = [row for pair in rng.choices(families, k=len(families)) for row in pair]
                truth, guesses = map(list, zip(*draws, strict=True))
                sample = point(truth, guesses)
                scores.append(sample["f1"])
                intervals[key].append(float(sample["f1"]))
                wider_truth.extend(truth)
                wider_guesses.extend(guesses)
            intervals["macro_f1"].append(mean(scores))
            for key in ("precision", "recall", "false_negative_rate"):
                intervals[key].append(float(point(wider_truth, wider_guesses)[key]))
        output["paired_family_bootstrap_95"] = {
            key: np.quantile(values, (0.025, 0.975)).tolist() for key, values in intervals.items()
        }
    return output


def bins(probabilities: list[float], labels: list[bool]) -> list[dict[str, Any]]:
    rows: list[list[tuple[float, bool]]] = [[] for _ in range(10)]
    for probability, label in zip(probabilities, labels, strict=True):
        rows[min(9, int(probability * 10))].append((probability, label))
    return [
        {
            "bin": index,
            "support": len(row),
            "mean_probability": mean(p for p, _ in row),
            "observed_rate": mean(y for _, y in row),
        }
        for index, row in enumerate(rows)
        if row
    ]


def ml_quality(
    model: Model, cases: list[Case], *, bootstrap: bool = True, varied: bool = False
) -> dict[str, Any]:
    calls, anchors = call_records(cases, varied=varied)
    batch = replies(model, calls, anchors)
    matched = [
        next(p for p in row if p.category == case.category)
        for case, row in zip(cases, batch, strict=True)
    ]
    hits = [p.probability >= p.high for p in matched]
    result = summary(cases, hits, bootstrap=bootstrap)
    result["abstentions"] = sum(p.low <= p.probability < p.high for p in matched)
    result["classification_coverage"] = 1 - result["abstentions"] / len(cases)
    result["ece_by_category"] = {}
    result["reliability"] = {}
    result["calibration_support"] = {}
    for domain in CATEGORIES:
        observed = [
            (case.positive, pred)
            for case, pred in zip(cases, matched, strict=True)
            if case.category == domain
        ]
        y, p = [r[0] for r in observed], [r[1].probability for r in observed]
        result["ece_by_category"][domain] = metrics(y, p, 0.5)["ece"]
        result["reliability"][domain] = bins(p, y)
        result["calibration_support"][domain] = len(y)
    result["errors"] = [
        {
            "family": case.group,
            "category": case.category,
            "language": case.language,
            "outcome": "miss" if case.positive else "false_alert",
            "score": prediction.probability,
            "threshold": prediction.high,
        }
        for case, prediction, detected in zip(cases, matched, hits, strict=True)
        if case.positive != detected
    ]
    result["review_tradeoff"] = [
        {
            "score_floor": floor,
            "review_calls": sum(p.probability >= floor for p in matched),
            "missed_positives": sum(
                c.positive and p.probability < floor for c, p in zip(cases, matched, strict=True)
            ),
        }
        for floor in (0.05, 0.1, 0.2, 0.35, 0.5, 0.7)
    ]
    return result


class ObservedMock(MockJudge):
    def __init__(self) -> None:
        super().__init__("support")
        self.requests = 0

    async def decide(self, question: Any) -> Any:
        self.requests += 1
        return await super().decide(question)


async def ablate(model: Model, cases: list[Case], *, varied: bool = False) -> dict[str, Any]:
    items, anchors = call_records(cases, varied=varied)
    policy = select_policy(None)
    output = {}
    for label, selected, judge in (
        ("tier0", None, None),
        ("tier0_tier1", model, None),
        ("tier0_tier1_mock_judge", model, ObservedMock()),
    ):
        cpu = CpuAudit(policy, selected)
        turn_hits = []
        category_call_hits = []
        call_routes = []
        issues: Counter[str] = Counter()
        review = complete = 0
        for case, item, anchor in zip(cases, items, anchors, strict=True):
            result = await with_judge(item, cpu(item), judge, high=False)
            turn_hits.append(
                any(
                    s.category == case.category and s.evidence.event_ref == anchor
                    for s in result.findings
                )
            )
            category_call_hits.append(any(s.category == case.category for s in result.findings))
            call_routes.append(bool(result.findings) or not result.complete)
            issues.update(issue.reason for issue in result.issues)
            review += result.status == Outcome.REVIEW
            complete += result.complete
        output[label] = {
            "anchored_turn_detection": summary(cases, turn_hits),
            "category_call_detection": summary(cases, category_call_hits),
            "call_routing": summary(cases, call_routes),
            "review_calls": review,
            "audit_coverage": complete / len(cases),
            "mock_requests": judge.requests if judge else 0,
            "issues": dict(issues),
        }
    return output


def fit() -> tuple[Model, Model, dict[str, Any]]:
    prior, _ = dataset()
    public = public_data(Path("data/public_samples.jsonl"))
    benign = [
        Example("train", "public-bitext", "customer", "", row["text"], None)
        for row in public
        if row["source"].startswith("bitext/")
    ]
    original = [*prior, *benign]
    development = read_panel("development")
    final_standard = read_panel("standard")
    final_adversarial = read_panel("adversarial")
    check = leakage(
        [(r.previous, r.text) for r in original] + [(c.previous, c.current) for c in development],
        final_standard + final_adversarial,
    )
    baseline = train(original, revision=3)
    candidates = {
        "phase3": baseline,
        "group_role_weighted": train(original, revision=3, group_weighted=True),
        "group_role_indic": train(original, revision=4, group_weighted=True),
    }
    dev_scores = {
        name: ml_quality(model, development, bootstrap=False) for name, model in candidates.items()
    }
    chosen = max(candidates, key=lambda name: dev_scores[name]["macro_f1"])
    winner = candidates[chosen]
    panels = {}
    for name, panel in (("standard", final_standard), ("adversarial", final_adversarial)):
        counts = Counter(row.language for row in panel)
        panels[name] = {
            "sample_count": len(panel),
            "families": len({c.group for c in panel}),
            "language": counts,
            "dataset_sha256": digest(
                [(c.group, c.language, c.previous, c.current, c.positive) for c in panel]
            ),
            "before": ml_quality(baseline, panel),
            "after": ml_quality(winner, panel),
            "ablation": asyncio.run(ablate(winner, panel)),
        }
    return (
        winner,
        baseline,
        {
            "selected": chosen,
            "selected_hash": winner.version,
            "baseline_hash": baseline.version,
            "development": dev_scores,
            "final": panels,
            "evaluation_contract": {
                "selection": "Highest macro F1 on development only; fixed before testing.",
                "turn_model": "A positive exceeds the class calibration action threshold.",
                "turn_pipeline": "A finding in the labeled category at the annotated event, including triage.",
                "category_call": "A finding in the labeled category anywhere in the call.",
                "call_routing": "Any category finding or incomplete audit prompts attention.",
            },
            "leakage": check,
            "bootstrap": {
                "unit": "paired scenario family, stratified by category",
                "seed": BOOTSTRAP_SEED,
                "trials": BOOTSTRAP_TRIALS,
            },
            "model_card": {
                "dataset_sha256": winner.artifact["dataset_sha256"],
                "configuration_sha256": winner.artifact["config_sha256"],
                "model_sha256": winner.version,
                "selected_candidate": chosen,
                "train_families": len({r.family for r in original if r.split == "train"}),
                "calibration_families": len(
                    {r.family for r in original if r.split == "calibration"}
                ),
                "thresholds": {
                    c: {"high": v["high"], "low": v["low"]} for c, v in winner.classes.items()
                },
                "status": "Synthetic data authored for this audit; intended for reviewer triage.",
            },
            "public_text": external_evaluation(public),
            "public_slice_sha256": digest(public),
            "limitations": [
                "One authoring workflow and paired synthetic scenarios. No independent human labeling or real fintech population sample.",
                "Turn and call targets cover the seven Tier 1 domains. Other policy invariants use separately authored tests.",
                "The mock judge measures integration only. Live provider accuracy is unmeasured.",
            ],
        },
    )
