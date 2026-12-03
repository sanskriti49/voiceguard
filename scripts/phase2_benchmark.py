"""Compare equivalent 40-turn workloads and measure paced hybrid runs."""

import asyncio
import cProfile
import json
import platform
import pstats
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter
from typing import Any, Literal

import psutil
from benchmark import generate

from voiceguard.audit import audit
from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load
from voiceguard.learning import Model, prepare
from voiceguard.processing import Settings, latency_summary, process
from voiceguard.store import Store

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def rss() -> Any:
    proc = psutil.Process()
    initial = proc.memory_info().rss
    memory = {
        "initial_rss_bytes": initial,
        "peak_rss_bytes": initial,
        "peak_tree_rss_bytes": initial,
    }
    stop = Event()

    def sample() -> None:
        while not stop.wait(0.02):
            own = proc.memory_info().rss
            memory["peak_rss_bytes"] = max(memory["peak_rss_bytes"], own)
            children = 0
            for child in proc.children(recursive=True):
                try:
                    children += child.memory_info().rss
                except psutil.NoSuchProcess:
                    continue
            memory["peak_tree_rss_bytes"] = max(memory["peak_tree_rss_bytes"], own + children)

    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield memory
    finally:
        stop.set()
        thread.join()


def summary(count: int, elapsed: float) -> dict[str, float]:
    return {"seconds": elapsed, "calls_per_s": count / elapsed, "turns_per_s": count * 40 / elapsed}


def phase1(path: Path, count: int) -> dict[str, Any]:
    policy = select_policy(None)
    with rss() as memory:
        start = perf_counter()
        batch = load(path)
        latency = []
        incomplete = []
        for item in batch.calls:
            tick = perf_counter()
            result = audit(item, policy)
            result.model_dump_json()
            if not result.complete:
                incomplete.extend(i.reason for i in result.issues)
            latency.append((perf_counter() - tick) * 1000)
        elapsed = perf_counter() - start
    assert len(batch.calls) == count and not batch.dead_letters
    return (
        summary(count, elapsed)
        | memory
        | {"calls": count, "latency_ms": latency_summary(latency), "incomplete": incomplete}
    )


def phase2(
    path: Path,
    database: Path,
    cpu: CpuAudit,
    count: int,
    turns: float = 0,
    *,
    mode: Literal["thread", "process"] = "thread",
    workers: int = 2,
) -> dict[str, Any]:
    with rss() as memory:
        start = perf_counter()
        batch = load(path)
        store = Store(database)
        try:
            result = asyncio.run(
                process(
                    batch,
                    store,
                    cpu,
                    Settings(calls_per_second=turns / 40, mode=mode, workers=workers),
                )
            )
        finally:
            store.close()
        elapsed = perf_counter() - start
    assert len(result.results) == count
    return (
        summary(count, elapsed)
        | memory
        | {
            "calls": count,
            "offered_turns_per_s": turns,
            "workers": workers,
            "mode": mode,
            "commit_latency_ms": result.latency_ms,
            "pending_queue_peak": result.queue_peak,
            "counters": result.counters,
            "attempts_failed": result.attempts_failed,
            "incomplete": [
                issue.reason for r in result.results if not r.complete for issue in r.issues
            ],
        }
    )


def profile(cpu: CpuAudit, path: Path) -> list[dict[str, object]]:
    batch = load(path)
    profiler = cProfile.Profile()
    with profiler:
        for item in batch.calls[:15]:
            cpu(item)
    details = pstats.Stats(profiler).sort_stats("cumulative")
    rows = sorted(details.stats.items(), key=lambda item: item[1][3], reverse=True)
    return [
        {
            "file": Path(file).name,
            "line": line,
            "function": name,
            "cumulative_seconds": round(stats[3], 5),
        }
        for (file, line, name), stats in rows[:14]
    ]


def main() -> None:
    with TemporaryDirectory() as folder:
        directory = Path(folder)
        corpus = directory / "benchmark.jsonl"
        generate(corpus, 160)
        base = phase1(corpus, 160)
        prepare(directory)
        model = Model.load(directory / "model.json")
        cpu = CpuAudit(select_policy(None), model)
        bottlenecks = profile(cpu, corpus)
        capacity = phase2(corpus, directory / "capacity.sqlite", cpu, 160)
        generate(corpus, 24)
        average = phase2(corpus, directory / "average.sqlite", cpu, 24, 46.3)
        generate(corpus, 160)
        peak = phase2(corpus, directory / "peak.sqlite", cpu, 160, 463)
        process_peak = phase2(
            corpus, directory / "process.sqlite", cpu, 160, 463, mode="process", workers=3
        )
    report = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "turns_per_call": 40,
        "model_sha256": model.version,
        "notes": "RSS sampled at 20 ms. Tree RSS sums the parent and workers. "
        "Tier 0 latency excludes ingestion. Hybrid latency is offer-to-commit.",
        "equivalent_tier0": base,
        "hybrid_capacity": capacity,
        "hybrid_average": average,
        "hybrid_peak": peak,
        "hybrid_process_peak": process_peak,
        "cpu_profile_top": bottlenecks,
    }
    path = ROOT / "reports/phase2_benchmark.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: {"turns_per_s": v["turns_per_s"], "peak_rss_bytes": v["peak_rss_bytes"]}
                for k, v in report.items()
                if isinstance(v, dict)
            }
        )
    )


if __name__ == "__main__":
    main()
