"""Generate a standalone empirical report from executed offline experiments."""

import argparse
import asyncio
import html
import json
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any

from .cli import select_policy
from .corrective import fit
from .hybrid import CpuAudit
from .judge import MockJudge
from .learning import Model, public_data
from .phase4_perf import SEED, environment, experiment, measure, workload
from .processing import Settings


def read_json(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object")
    return parsed


async def short_runs(model: Model, *, count: int = 72) -> dict[str, Any]:
    raw = workload(count)
    policy = select_policy(None)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        measurements = {}
        for name, model_option, judge in (
            ("tier0", None, None),
            ("tier0_tier1", model, None),
            ("tier0_tier1_mock_judge", model, MockJudge("support")),
        ):
            candidate = Model(model.artifact, cache_size=0) if model_option else None
            measurements[name] = await measure(
                root / f"{name}.db",
                raw,
                CpuAudit(policy, candidate, trace_monitors=True),
                Settings(),
                0,
                0,
                judge=judge,
            )
        return measurements


def format_value(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    if value is None:
        return "—"
    if isinstance(value, (list, tuple)):
        return " / ".join(format_value(v) for v in value)
    return str(value)


def backlog_growth(row: dict[str, Any]) -> float | None:
    if row.get("tail_backlog_growth_events_per_s") is not None:
        return float(row["tail_backlog_growth_events_per_s"])
    windows = row["windows"]
    if len(windows) >= 4 and "outstanding_events" in windows[-4]:
        return float(
            (windows[-1]["outstanding_events"] - windows[-4]["outstanding_events"])
            / sum(window["duration_s"] for window in windows[-3:])
        )
    return None


def table(headers: list[str], rows: list[list[Any]], *, caption: str = "") -> str:
    return (
        "<div class='scroll'><table>"
        + ("<caption>" + html.escape(caption) + "</caption>" if caption else "")
        + "<thead><tr>"
        + "".join(f"<th scope='col'>{html.escape(x)}</th>" for x in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{html.escape(format_value(c))}</td>" for c in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def calibration_svg(rows: list[dict[str, Any]], label: str) -> str:
    points = " ".join(
        f"{36 + 192 * r['mean_probability']:.2f},{208 - 192 * r['observed_rate']:.2f}" for r in rows
    )
    return (
        f"<svg viewBox='0 0 245 250' role='img' aria-label='{html.escape(label, quote=True)}'>"
        "<path d='M36 16v192h192' fill='none' stroke='#63788b'/>"
        "<path d='M36 208 228 16' stroke='#adbcc9' stroke-dasharray='5 3'/>"
        f"<polyline points='{points}' fill='none' stroke='#0e6474' stroke-width='3'/>"
        + "".join(
            f"<circle cx='{36 + 192 * r['mean_probability']:.2f}' "
            f"cy='{208 - 192 * r['observed_rate']:.2f}' r='4' fill='#0e6474'/>"
            for r in rows
        )
        + "<text x='62' y='230'>Mean score</text><text x='4' y='14'>Observed rate</text></svg>"
    )


def draw(report: dict[str, Any]) -> str:
    evaluation = report["evaluation"]
    stabilization = report.get("stabilization", {})
    matched_section = ""
    if stabilization:
        matched_section = (
            "<section><h2>Matched Peak Throughput Trials</h2><p>"
            + html.escape(stabilization["finding"])
            + "</p>"
            + table(
                [
                    "Trial",
                    "Durable turns/s",
                    "Commit p99 ms",
                    "Queue p99 ms",
                    "Processing p99 ms",
                    "Write wait p99 ms",
                    "Loop lag p99 ms",
                    "SQLite commit p99 ms",
                ],
                [
                    [
                        name,
                        row["warm_turns_per_s"],
                        row["commit_ms"]["p99"],
                        row["queue_ms"]["p99"],
                        row["processing_ms"]["p99"],
                        row["write_wait_ms"]["p99"],
                        row["loop_lag_ms"]["p99"],
                        row["sqlite_commit_ms"]["p99"],
                    ]
                    for name, experiment in stabilization["runs"].items()
                    for row in experiment["trials"]["peak_process"]
                ],
                caption="463 offered turns/s, four warm workers, fixed synthetic partitions",
            )
            + "</section>"
        )
    hardening = evaluation.get("phase5", {})
    workload_summary = ""
    if hardening:
        heldout = hardening["fresh"]
        workload_summary = (
            "<section><h2>Decision Quality &amp; Review Workload</h2>"
            f"<p>{heldout['calls']} fresh labeled cases. Anchored model macro F1 "
            f"{heldout['model']['macro_f1']:.3f}. Model scores and uncertainty thresholds were retained.</p>"
            + table(
                [
                    "Panel",
                    "Before finding rows",
                    "Before distinct calls",
                    "After call tasks",
                    "Automatically recorded findings",
                    "Individual decisions outstanding",
                ],
                [
                    [
                        label,
                        row["before_finding_rows"],
                        row["before_calls"],
                        row["queued_calls"],
                        row["automatically_recorded_noncritical_findings"],
                        row["human_decisions_outstanding"],
                    ]
                    for label, row in (
                        ("Historical baseline panel", hardening["historical_workload"]),
                        ("Fresh holdout", heldout["workload"]),
                        ("Fresh plus deterministic safety cases", hardening["mixed_workload"]),
                    )
                ],
                caption="Persisted findings and review work measured on matched calls",
            )
            + "</section>"
        )
    history = [
        evaluation["final"][name].get("triage", {}).get("before", {})
        for name in ("standard", "adversarial")
    ]
    review_causes = table(
        ["Historical route evidence", "Calls"],
        [
            [
                "Strong deception on the opening disclosure",
                sum(
                    row.get("rule_event_call_support", {}).get(
                        "event-1 ML_DECEPTION contextual_signal", 0
                    )
                    for row in history
                ),
            ],
            [
                "Human handoff finding",
                sum(row.get("rule_call_support", {}).get("HUMAN_HANDOFF", 0) for row in history),
            ],
            [
                "Incomplete audit",
                sum(
                    row["calls"] - round(row["calls"] * row["audit_coverage"])
                    for row in history
                    if row
                ),
            ],
        ],
        caption="Historical baseline route diagnosis. Evidence may overlap.",
    )
    panels = []
    for name, panel in evaluation["final"].items():
        before, after = panel["before"], panel["after"]
        categories = [
            [
                c,
                row["positives"],
                row["negatives"],
                row["tp"],
                row["fp"],
                row["tn"],
                row["fn"],
                row["precision"],
                row["recall"],
                row["f1"],
                before["by_category"][c]["f1"],
                after["ece_by_category"][c],
                after["paired_family_bootstrap_95"][c],
            ]
            for c, row in after["by_category"].items()
        ]
        modes = [
            [
                tier,
                m["anchored_turn_detection"]["macro_f1"],
                m["category_call_detection"]["macro_f1"],
                m["call_routing"]["macro_f1"],
                m["call_routing"]["false_negative_rate"],
                m["review_calls"],
                m["audit_coverage"],
                m["mock_requests"],
            ]
            for tier, m in panel["ablation"].items()
        ]
        figures = "".join(
            "<figure>"
            + calibration_svg(rows, c + " calibration")
            + f"<figcaption>{html.escape(c)}</figcaption></figure>"
            for c, rows in after["reliability"].items()
        )
        panels.append(
            f"<section><h2>{html.escape(name.title())} evaluation</h2>"
            f"<p>{panel['sample_count']} scenarios in {panel['families']} paired families. "
            f"Macro F1 moved from {before['macro_f1']:.3f} to {after['macro_f1']:.3f}. "
            f"Model-only thresholding abstained on {after['abstentions']} scenarios. "
            f"Macro F1 95% CI is {format_value(after['paired_family_bootstrap_95']['macro_f1'])}.</p>"
            + table(
                [
                    "Category",
                    "Pos.",
                    "Neg.",
                    "TP",
                    "FP",
                    "TN",
                    "FN",
                    "Precision",
                    "Recall",
                    "F1",
                    "Before F1",
                    "ECE",
                    "F1 95% CI",
                ],
                categories,
                caption="Model-only anchored reply results",
            )
            + table(
                [
                    "Audit Mode",
                    "Anchored F1",
                    "Category call F1",
                    "Call routing F1",
                    "Miss rate",
                    "Review outcome",
                    "Audit coverage",
                    "Simulated Adjudication Calls",
                ],
                modes,
                caption="End-to-end audit ablation",
            )
            + table(
                [
                    "Arm",
                    "Review rate",
                    "Abstention",
                    "Coverage",
                    "Target misses",
                    "Positive calls marked CLEAN",
                    "Coercion hits",
                    "Coercion false alerts",
                    "Call-rule pairs",
                ],
                [
                    [
                        arm,
                        result["review_rate"],
                        result["abstention_rate"],
                        result["audit_coverage"],
                        result["missed_targets"],
                        result["positive_calls_marked_clean"],
                        result["anchored_coercion"]["hits"],
                        result["anchored_coercion"]["false_alerts"],
                        sum(result["rule_call_support"].values()),
                    ]
                    for arm, result in panel.get("triage", {}).items()
                ],
                caption="Call-level triage against authored labels",
            )
            + "<h3>Reliability curves</h3><div class='figures'>"
            + figures
            + "</div>"
            + table(
                ["Score floor", "Review candidates", "Missed positives"],
                [
                    [row["score_floor"], row["review_calls"], row["missed_positives"]]
                    for row in after["review_tradeoff"]
                ],
                caption="Targeted reply review trade-off",
            )
            + "</section>"
        )
    pace_rows = [
        [
            stage,
            workload_name,
            index + 1,
            row["calls"],
            round(row["turns"] / row["offered_turns_per_s"], 2),
            row["offered_turns_per_s"],
            row["turns_per_s"],
            row["dispatch_to_drain_turns_per_s"],
            row.get("warm_turns_per_s"),
            row.get("input_parse_s"),
            row.get("admission_s"),
            row.get("worker_startup_s"),
            backlog_growth(row),
            row["drain_after_offers_s"],
            row["commit_ms"]["p50"],
            row["commit_ms"]["p95"],
            row["commit_ms"]["p99"],
            row["queue_ms"]["p95"],
            row["processing_ms"]["p95"],
            row["write_wait_ms"]["p95"],
            row["peak_aggregate_rss_mib"],
            row["cpu_core_equivalents"],
            f"{row['queue_peak']}/{row['queue_capacity']}",
            row["committed_events"],
            row["expected_events"],
            row["attempt_failures"],
            row["incomplete"],
        ]
        for stage, runs in report["performance"].items()
        if stage in {"before", "intermediate", "after"}
        for workload_name, trials in runs.get("trials", {}).items()
        for index, row in enumerate(trials)
    ]
    capacity = (
        table(
            [
                "Build",
                "Load",
                "Trial",
                "Calls",
                "Offer s",
                "Offered/s",
                "Achieved/s",
                "Dispatch/s",
                "Warm durable/s",
                "Parse s",
                "Admission s",
                "Startup s",
                "Tail backlog growth/s",
                "Drain s",
                "p50 ms",
                "p95 ms",
                "p99 ms",
                "Queue p95 ms",
                "Processing p95 ms",
                "Write wait p95 ms",
                "RSS MiB",
                "CPU cores",
                "Queue peak",
                "Committed",
                "Expected",
                "Failed attempts",
                "Incomplete",
            ],
            pace_rows,
        )
        if pace_rows
        else ("<p>Run the expanded benchmark to populate sustained-load results.</p>")
    )
    ablation = table(
        ["Audit Mode", "Turns/s", "p50 ms", "p95 ms", "p99 ms", "RSS MiB", "Review calls"],
        [
            [
                name,
                row["turns_per_s"],
                row["commit_ms"]["p50"],
                row["commit_ms"]["p95"],
                row["commit_ms"]["p99"],
                row["peak_aggregate_rss_mib"],
                row["review_calls"],
            ]
            for name, row in report["performance"]["ablation"].items()
        ],
    )
    verification = report["verification"]
    return """<!doctype html><html lang='en'><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<title>VoiceGuard Evaluation &amp; Verification Report</title><style>
:root{color:#172c43;background:#f4f7fa;font:16px system-ui,sans-serif}
body{margin:0}main{max-width:96rem;margin:auto;padding:1.5rem clamp(.85rem,3vw,2.5rem)}
header{border-bottom:1px solid #b9c7d4;margin-bottom:1rem}h1{margin:.3rem 0}h2{margin-top:0}
section{margin:1.15rem 0;padding:1rem;background:white;border:1px solid #d8e2eb;border-radius:.55rem}
p,li{line-height:1.55}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;text-align:right;font-size:.87rem}
caption{text-align:left;font-weight:650;margin:.55rem 0}th,td{border-bottom:1px solid #d8e2eb;padding:.48rem .55rem;white-space:nowrap}
th{background:#eef4f9}td:first-child,th:first-child{text-align:left}.figures{display:grid;grid-template-columns:repeat(auto-fit,minmax(10rem,1fr));gap:.65rem}figure{margin:0}svg{width:100%;font-size:12px}
pre{white-space:pre-wrap;overflow-wrap:anywhere}details{margin:.75rem 0}summary{cursor:pointer}code{font-family:ui-monospace,monospace}
</style><main><header><h1>VoiceGuard Evaluation &amp; Verification Report</h1>
<p>Local performance, paired-family quality, and verification evidence.</p></header>""" + (
        "<section><h2>Experimental scope</h2><p>Offline synthetic fintech audits. "
        "Model selection uses only the development panel. Simulated adjudication (MockJudge) measures integration behavior only and does not represent external LLM accuracy.</p>"
        "<ul>"
        + "".join(f"<li>{html.escape(x)}</li>" for x in report["limitations"])
        + "</ul></section>"
        + workload_summary
        + "<section><h2>Review workload</h2>"
        + review_causes
        + "</section>"
        + "".join(panels)
        + "<section><h2>Critical rule recall</h2>"
        + table(
            ["Stage", "Calls caught", "Critical calls", "Expected rule findings", "Rule recall"],
            [
                [
                    name,
                    row["critical_calls_detected"],
                    row["critical_call_support"],
                    row["critical_rule_support"],
                    row["critical_rule_recall"],
                ]
                for name, row in evaluation.get("critical", {}).items()
            ],
            caption="Deterministic critical catalog",
        )
        + "</section>"
        + "<section><h2>Public text proxy</h2><p>Masked Civil Comments toxicity. "
        f"F1 {evaluation['public_text']['metrics']['f1']:.3f} on "
        f"{evaluation['public_text']['test']} items. See <code>data/DATASETS.md</code> for provenance.</p></section>"
        + matched_section
        + "<section><h2>Sustained capacity</h2>"
        + capacity
        + "<h3>Unpaced audit ablation</h3>"
        + ablation
        + "</section>"
        + "<section><h2>Verification and reproducibility</h2><p><code>make run</code> generates the quick report. "
        "<code>make bench</code> runs the matched repeated load experiment.</p>"
        + (
            "<pre>" + html.escape(json.dumps(verification, indent=2)) + "</pre>"
            if verification
            else "<p>Verification results are supplied by the test and coverage runner.</p>"
        )
        + "<details><summary>Machine-readable experiment details</summary><pre>"
        + html.escape(json.dumps(report, indent=2))
        + "</pre></details></section></main></html>"
    )


def atomic_text(path: Path, value: str) -> None:
    staged = path.with_suffix(path.suffix + ".staged")
    staged.write_text(value, encoding="utf-8")
    staged.replace(path)


def merge_trials(paths: list[Path]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for path in paths:
        result = read_json(path)
        if not merged:
            merged = result
            continue
        keys = ("policy", "model", "semantics")
        if any(merged[key] != result[key] for key in keys):
            raise ValueError("incompatible load runs")
        if merged["environment"]["seed"] != result["environment"]["seed"]:
            raise ValueError("incompatible load seeds")
        if merged["trials"].keys() & result["trials"].keys():
            raise ValueError("duplicate load scenarios")
        merged["trials"].update(result["trials"])
    return merged


def generate(
    output: Path,
    *,
    before: Path | None = None,
    intermediate: Path | None = None,
    after: list[Path] | None = None,
    quick: Path | None = None,
    verification: Path | None = None,
    stabilization: Path | None = None,
    expanded: bool = False,
    seconds: int = 45,
    trials: int = 2,
    evaluation_path: Path | None = None,
    model_path: Path | None = None,
) -> dict[str, Any]:
    if evaluation_path and model_path:
        details = read_json(evaluation_path)
        winner = Model.load(model_path)
        baseline = Model.load(model_path.with_name("phase4-control.json"))
        if (
            details.get("selected_hash") != winner.version
            or details.get("baseline_hash") != baseline.version
        ):
            raise ValueError("evaluation and model fingerprints differ")
    else:
        winner, baseline, details = fit()
    if expanded:
        scenarios = {"peak_process", "above_process", "saturation_process"}
        measured_before = asyncio.run(
            experiment(
                baseline,
                "candidate",
                seconds=seconds,
                trials=trials,
                include=scenarios,
                warm=True,
                phase4_control=True,
            )
        )
        measured_after = asyncio.run(
            experiment(
                winner, "candidate", seconds=seconds, trials=trials, include=scenarios, warm=True
            )
        )
    else:
        measured_before = read_json(before)
        measured_after = merge_trials(after or [])
    policy = select_policy(None)
    provenance = Counter(
        (row["source"], row["revision"], row["license"])
        for row in public_data(Path("data/public_samples.jsonl"))
    )
    details["model_card"]["training_configuration"] = winner.artifact["config"]
    reuse = read_json(quick)
    if reuse and (
        reuse["policy_sha256"] != policy.sha256
        or reuse["evaluation"]["selected_hash"] != winner.version
    ):
        raise ValueError("quick run and selected model fingerprints differ")
    perf = {
        "before": measured_before,
        "intermediate": read_json(intermediate),
        "after": measured_after,
        "ablation": reuse["performance"]["ablation"] if reuse else asyncio.run(short_runs(winner)),
    }
    load_trials = measured_after.get("trials", {})
    peak_mode = "peak_process" if load_trials.get("peak_process") else "peak"
    load_peaks = load_trials.get(peak_mode, [])
    warm_rates = [
        row["warm_turns_per_s"] for row in load_peaks if row.get("warm_turns_per_s") is not None
    ]
    report = {
        "schema": 1,
        "environment": environment(),
        "policy_sha256": policy.sha256,
        "dataset_provenance": "data/DATASETS.md",
        "public_source_manifest": [
            {"source": source, "revision": revision, "license": license_, "masked_rows": count}
            for (source, revision, license_), count in sorted(provenance.items())
        ],
        "evaluation": details,
        "performance": perf,
        "verification": read_json(verification),
        "stabilization": read_json(stabilization),
        "load_summary": {
            "peak_mode": peak_mode if load_peaks else None,
            "peak_trials": len(load_peaks),
            "median_dispatch_turns_per_s": median(
                row["dispatch_to_drain_turns_per_s"] for row in load_peaks
            )
            if load_peaks
            else None,
            "median_achieved_turns_per_s": median(row["turns_per_s"] for row in load_peaks)
            if load_peaks
            else None,
            "median_warm_committed_turns_per_s": median(warm_rates) if warm_rates else None,
        },
        "reproducibility": {
            "training": "make run",
            "expanded_load": "make bench",
            "load_driver": (
                "uv run --locked --offline python -m voiceguard.phase4_perf "
                "--model reports/latest/model.json --warm --scenario peak_process --output reports/load.json"
            ),
            "coverage": ("uv run --locked coverage run --branch --source=voiceguard -m pytest -q"),
            "invariant_mutations": "uv run --locked python scripts/mutate_phase4.py",
            "load_seed": SEED,
            "policy": "voiceguard policy validate",
        },
        "limitations": [
            *details["limitations"],
            "The load driver paces offers from an immutable file to local bounded call lanes. Network latency is outside the measured intervals.",
            "Matched warm trials disable whole-row caching. The historical baseline uses earlier weighting and scores procedural turns.",
            "Finite local trials characterize this host. Longer runs, actual call traffic and fleet availability remain unvalidated.",
            "Warm offers begin after durable admission and all worker handshakes. Cold total throughput includes input parsing and starts.",
        ],
    }
    output.mkdir(parents=True, exist_ok=True)
    winner.save(output / "model.json")
    baseline.save(output / "phase4-control.json")
    atomic_text(output / "model_card.json", json.dumps(details["model_card"], indent=2) + "\n")
    atomic_text(output / "metrics.json", json.dumps(report, indent=2) + "\n")
    atomic_text(output / "report.html", draw(report))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--intermediate", type=Path)
    parser.add_argument("--after", type=Path, action="append")
    parser.add_argument("--quick", type=Path)
    parser.add_argument("--verification", type=Path)
    parser.add_argument("--stabilization", type=Path)
    parser.add_argument("--expanded", action="store_true")
    parser.add_argument("--seconds", type=int, default=90, choices=range(10, 121), metavar="10–120")
    parser.add_argument("--trials", type=int, default=2, choices=(1, 2, 3))
    parser.add_argument("--evaluation", type=Path)
    parser.add_argument("--model", type=Path)
    args = parser.parse_args()
    report = generate(
        args.output,
        before=args.before,
        intermediate=args.intermediate,
        after=args.after,
        quick=args.quick,
        verification=args.verification,
        stabilization=args.stabilization,
        expanded=args.expanded,
        seconds=args.seconds,
        trials=args.trials,
        evaluation_path=args.evaluation,
        model_path=args.model,
    )
    print(
        json.dumps(
            {
                "report": str(args.output / "report.html"),
                "selected": report["evaluation"]["selected"],
                "peak": report["load_summary"],
            }
        )
    )


if __name__ == "__main__":
    main()
