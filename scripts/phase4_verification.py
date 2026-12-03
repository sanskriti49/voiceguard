"""Summarize measured coverage, test output, and optional smoke artifact."""

import argparse
import json
import re
from pathlib import Path

CORE = {
    "audit.py",
    "hybrid.py",
    "ingest.py",
    "models.py",
    "normalize.py",
    "privacy.py",
    "processing.py",
    "store.py",
    "streaming.py",
    "temporal.py",
    "verdict.py",
    "judge.py",
}


def coverage_summary(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    modules = {
        Path(path.replace("\\", "/")).name: info["summary"]
        for path, info in payload["files"].items()
        if Path(path.replace("\\", "/")).name in CORE
    }
    if modules.keys() != CORE:
        raise ValueError("coverage missing required module")
    covered = sum(info["covered_lines"] for info in modules.values())
    statements = sum(info["num_statements"] for info in modules.values())
    branches = sum(info.get("num_branches", 0) for info in modules.values())
    return {
        "line_percent": 100 * covered / statements,
        "target_percent": 90,
        "covered_lines": covered,
        "statements": statements,
        "branch_percent": (
            100 * sum(info.get("covered_branches", 0) for info in modules.values()) / branches
            if branches
            else None
        ),
        "modules": modules,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--coverage", type=Path, required=True)
    p.add_argument("--test-log", type=Path, required=True)
    p.add_argument("--mutations", type=Path)
    p.add_argument("--adapters", type=Path)
    p.add_argument("--make-log", type=Path)
    p.add_argument("--workflow", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    match = re.search(r"(\d+) passed", args.test_log.read_text(encoding="utf-8-sig"))
    if not match:
        raise ValueError("passing test summary missing")
    output = {"tests_passed": int(match[1]), "coverage": coverage_summary(args.coverage)}
    if args.mutations:
        output["mutations"] = json.loads(args.mutations.read_text(encoding="utf-8"))
    if args.adapters:
        output["adapter_smoke"] = json.loads(args.adapters.read_text(encoding="utf-8-sig"))
    if args.make_log:
        timing = re.search(
            r"elapsed_seconds=([0-9.]+)", args.make_log.read_text(encoding="utf-8-sig")
        )
        if not timing:
            raise ValueError("make run timer missing")
        output["make_run_seconds"] = float(timing[1])
    if args.workflow:
        output["workflow_smoke"] = json.loads(args.workflow.read_text(encoding="utf-8-sig"))
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in output["coverage"].items() if k != "modules"}))


if __name__ == "__main__":
    main()
