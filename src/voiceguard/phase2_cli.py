"""CLI wiring keeps the established deterministic entry point intact."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, cast

from pydantic import TypeAdapter

from .corpus import CATEGORIES
from .hybrid import CpuAudit
from .ingest import load
from .judge import HttpJudge
from .learning import Model, prepare
from .policy import Policy
from .processing import Settings, process
from .store import Store, coordinator


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--queue", type=int, default=8)
    parser.add_argument("--mode", choices=("thread", "process"), default="thread")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--confidence-floor", type=float, default=0.0)
    parser.add_argument("--thresholds", type=Path)
    parser.add_argument("--promote-contextual", action="store_true")
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--judge-high", action="store_true")


def training(path: Path | None, *, recipe: str) -> int:
    if recipe in ("baseline", "phase2"):
        card = prepare(path or Path("reports/baseline"))
        print(
            json.dumps({"model_sha256": card["model_sha256"], "split_counts": card["split_counts"]})
        )
        return 0
    from .corrective import frozen_models

    target = (path or Path("reports/latest")) / "model.json"
    model, _, _ = frozen_models()
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as staging:
        staged = Path(staging) / target.name
        model.save(staged)
        staged.replace(target)
    print(json.dumps({"model_sha256": model.version, "model": target.as_posix()}))
    return 0


def read_thresholds(path: Path) -> dict[str, tuple[float, float]]:
    with path.open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("threshold configuration too large")
    adapter = TypeAdapter(dict[str, tuple[float, float]])
    result = adapter.validate_json(raw, strict=True)
    if set(result) - CATEGORIES.keys() or not all(
        0 <= low < high <= 1 for low, high in result.values()
    ):
        raise ValueError("invalid threshold configuration")
    return result


def durable(args: argparse.Namespace, policy: Policy, *, retry: bool) -> int:
    model = Model.load(args.model) if args.model else None
    mode = cast(Literal["thread", "process"], args.mode)
    settings = Settings(
        workers=args.workers,
        capacity=args.queue,
        mode=mode,
        timeout=args.timeout,
        attempts=args.attempts,
        judge_high=args.judge_high,
    )
    if not 0 <= args.confidence_floor <= 1 or (args.judge_high and not args.judge):
        raise ValueError("invalid audit configuration")
    thresholds = read_thresholds(args.thresholds) if args.thresholds else {}
    cpu = CpuAudit(policy, model, args.confidence_floor, args.promote_contextual, thresholds)
    batch = load(args.file)
    db = (args.db or Path("reports/voiceguard.sqlite3")).resolve()
    db.parent.mkdir(parents=True, exist_ok=True)

    async def run() -> int:
        judge = HttpJudge.from_environment() if args.judge else None
        try:
            with coordinator(db):
                store = Store(db)
                try:
                    report = await process(batch, store, cpu, settings, judge=judge, retry=retry)
                finally:
                    store.close()
        finally:
            if judge:
                await judge.close()
        complete = (
            bool(report.results)
            and not batch.dead_letters
            and all(result.complete for result in report.results)
        )
        print(
            json.dumps(
                {
                    "policy_sha256": policy.sha256,
                    "complete": complete,
                    "calls": [result.model_dump(mode="json") for result in report.results],
                    "dead_letters": [r.model_dump(mode="json") for r in batch.dead_letters],
                    "ledger": report.counters,
                    "queue_peak": report.queue_peak,
                    "latency_ms": report.latency_ms,
                },
                indent=2,
            )
        )
        return 0 if complete else 1

    return asyncio.run(run())
