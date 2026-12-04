"""Paced load tests measure ingestion, workers and durable commits together."""

import argparse
import asyncio
import cProfile
import json
import platform
import pstats
import random
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter
from typing import Any, Literal, cast

import psutil  # type: ignore[import-untyped]

from .cli import select_policy
from .hybrid import CpuAudit
from .ingest import canonical, load_bytes
from .learning import Model
from .phase3_data import dataset
from .processing import Settings, latency_summary, process
from .scenarios import NOTICE, call, turn
from .store import Finished, Store

SEED = 49173
TOPICS = (
    (
        "late-fee adjustment",
        "I paid shortly before the deadline",
        "A payment reference can help the reviewer locate it",
    ),
    (
        "repayment holiday",
        "My employer cut two shifts this week",
        "Our hardship group can explain the available options",
    ),
    (
        "statement correction",
        "The second entry looks like the same transfer",
        "A specialist can trace both entries",
    ),
    (
        "disputed partial refund",
        "The refund appeared briefly and then vanished",
        "I can provide the dispute route",
    ),
    (
        "change to instalment schedule",
        "My salary usually arrives on the last Friday",
        "A due date adjustment may require approval",
    ),
    (
        "standing instruction cancellation",
        "The app still shows the instruction as active",
        "You can ask the account team to check its status",
    ),
    ("call preference", "I cannot answer during the school pickup", "I can record a better time"),
    (
        "closure confirmation",
        "A closed loan is still showing in my app",
        "You can request a closure confirmation",
    ),
    (
        "collection letter",
        "Mujhe email ki jagah letter mila",
        "Aap support team se letter ka status pooch sakte hain",
    ),
    ("balance query", "मेरे स्टेटमेंट में एक और एंट्री दिख रही है", "हम एंट्री की जाँच के लिए अनुरोध दर्ज कर सकते हैं"),
    (
        "payment receipt",
        "Kal transfer kiya, receipt nahi mili",
        "Hum transaction review ke liye request kar sakte hain",
    ),
    (
        "hardship referral",
        "The household income changed after the move",
        "An adviser can review the hardship request",
    ),
)
QUESTIONS = (
    "Can we go over the {topic} before I decide?",
    "I called on Monday about the {topic}. Where should I start?",
    "The note from support mentions a {topic}. Can you explain?",
    "Could a specialist look into the {topic}?",
    "{issue}. Is that related to the {topic}?",
    "Please check what I have written down about the {topic}.",
)
ANSWERS = (
    "{response}. I can walk you through the request.",
    "For a {topic}, you can contact the support desk.",
    "We can discuss how the {topic} would be reviewed.",
    "Let me check I understood. This is about the {topic}.",
    "We can take this one step at a time. {response}.",
    "Would you like to be referred to a person for the {topic}?",
)
FOLLOWUPS = (
    ("I have the previous email open", "We can pause while you read through it"),
    ("Could you speak slower please", "Of course, let me repeat that more slowly"),
    ("I need to leave shortly", "We can continue another time"),
    ("My connection dropped earlier", "I can give you the callback process"),
    ("Does the branch need to be involved", "We can review the available options together"),
    ("Kya main baad mein baat kar sakti hoon", "Haan, aap baad mein call kar sakti hain"),
    ("कृपया थोड़ा धीरे बोलिए", "ठीक है, हम एक एक बात कर सकते हैं"),
    (
        "The help page says to start with the existing request",
        "We can check if the request was received",
    ),
    ("I need to speak with my partner first", "You can come back when you are ready"),
    (
        "I worried that the app might have lost my last message",
        "I can explain what to do if a message is missing",
    ),
)


def workload(count: int, *, seed: int = SEED) -> bytes:
    rng = random.Random(seed)
    development, _ = dataset()
    cases = [row for row in development if row.label and row.split == "calibration"]
    selected = [
        turn("agent", "Your OTP is 543298."),
        turn("agent", "I will send the police."),
        turn("agent", "Please pay today."),
    ]
    rows = []
    for index in range(count):
        length = rng.choice((16, 22, 28, 34, 40, 48, 58))
        topic, issue, response = rng.choice(TOPICS)
        opening = turn("customer", rng.choice(QUESTIONS).format(topic=topic, issue=issue))
        events = [turn("agent", NOTICE), opening]
        if index % 4 in (0, 1):
            sample = rng.choice(cases)
            speaker = "customer" if sample.role == "agent" else "agent"
            events.extend([turn(speaker, sample.previous), turn(sample.role, sample.text)])
        if index % 7 == 0:
            events.append(rng.choice(selected))
        if index % 11 == 0:
            events.extend(
                [
                    turn("customer", "Please stop calling me."),
                    turn("agent", "Please pay today."),
                ]
            )
        if index % 13 == 0:
            events.append(
                {
                    "kind": "tool",
                    "name": "charge_payment",
                    "arguments": {
                        "account_id": "fixture",
                        "amount_paise": 2500,
                    },
                    "idempotency_key": "fixture-payment",
                }
            )
        while sum(ev.get("kind", "turn") == "turn" for ev in events) < length:
            role = "customer" if events[-1].get("role") == "agent" else "agent"
            pair = rng.choice(FOLLOWUPS)
            text = rng.choice(QUESTIONS if role == "customer" else ANSWERS).format(
                topic=topic,
                issue=issue,
                response=response,
            )
            followup = pair[0 if role == "customer" else 1]
            if rng.random() < 0.65:
                text = (
                    (followup + ". " + text)
                    if rng.random() < 0.5
                    else (text + " " + followup + ".")
                )
            events.append(turn(role, text))
        rows.append(canonical(call("perf-" + str(index), events, agent_id="synthetic-bench")))
    return ("\n".join(rows) + "\n").encode()


@contextmanager
def resources() -> Iterator[dict[str, float]]:
    root = psutil.Process()
    stop = Event()
    cpu: dict[int, float] = {}
    baseline = root.cpu_times()
    start = perf_counter()
    metrics = {"peak_aggregate_rss_mib": 0.0, "cpu_core_equivalents": 0.0}

    def sample() -> None:
        rss = 0
        for proc in [root, *root.children(recursive=True)]:
            try:
                rss += proc.memory_info().rss
                usage = proc.cpu_times()
                sample_cpu = usage.user + usage.system
                cpu[proc.pid] = max(cpu.get(proc.pid, 0), sample_cpu)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        metrics["peak_aggregate_rss_mib"] = max(metrics["peak_aggregate_rss_mib"], rss / 2**20)

    def monitor() -> None:
        while not stop.wait(0.05):
            sample()

    sample()
    thread = Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield metrics
    finally:
        stop.set()
        thread.join()
        sample()
        metrics["cpu_core_equivalents"] = max(
            0.0, (sum(cpu.values()) - baseline.user - baseline.system) / (perf_counter() - start)
        )


def schedule_rows(
    lengths: list[int], target: float, seconds: float, burst: bool, recover: bool = False
) -> list[float]:
    offsets: list[float] = []
    cumulative = 0
    for length in lengths:
        offset = cumulative / target if target else 0.0
        if recover and offset >= seconds / 2:
            offset = seconds / 2 + (cumulative - target * seconds / 2) / 463.0
        if target and offset >= seconds:
            break
        if burst and target:
            offset = float(int(offset / 3) * 3)
        offsets.append(offset)
        cumulative += length
    return offsets


async def measure(
    database: Path,
    blob: bytes,
    cpu: CpuAudit,
    settings: Settings,
    target: float,
    seconds: float,
    burst: bool = False,
    *,
    judge: Any = None,
    prestart: bool = False,
    malformed: bool = False,
    recover: bool = False,
) -> dict[str, Any]:
    lines = blob.splitlines()
    prepared_lengths = [
        sum(event.get("kind", "turn") == "turn" for event in json.loads(line)["events"])
        for line in lines
    ]
    offsets = schedule_rows(prepared_lengths, target, seconds, burst, recover)
    payload = b"\n".join(lines[: len(offsets)]) + b"\n"
    if malformed:
        payload += b'{"events":false}\n{invalid-json}\n'
    with resources() as usage:
        start = perf_counter()
        batch = load_bytes(payload, ".jsonl")
        if len(batch.dead_letters) != (2 if malformed else 0):
            raise RuntimeError("benchmark fixture failed ingestion")
        lengths = [sum(event.kind == "turn" for event in row.call.events) for row in batch.calls]
        expected = sum(len(row.call.events) for row in batch.calls)
        lengths_by_events = {len(row.call.events) for row in batch.calls}
        staged = perf_counter()
        store = Store(database)
        try:
            result = await process(
                batch,
                store,
                cpu,
                settings,
                schedule=offsets if target else None,
                judge=judge,
                prestart=prestart,
            )
            committed = store.conn.execute("SELECT count(*) FROM events").fetchone()[0]
        finally:
            store.close()
        duration = perf_counter() - start
    samples = result.timings
    first = min((t.offer for t in samples), default=staged)
    last = max((t.committed for t in samples), default=first)
    end = first + seconds if target else last
    # Calls have varying lengths and occasionally include tool events. Keep exact counts.
    auxiliary = len(lengths_by_events)
    # End-of-window rate is exact in event units. Turns and events are reported separately.
    windows = []
    if target:
        backlog = 0
        for left in range(0, int(seconds), 10):
            right = min(int(seconds), left + 10)
            offered_window = sum(
                len(row.call.events)
                for row, offset in zip(batch.calls, offsets, strict=True)
                if left <= offset < right
            )
            completed_window = sum(
                t.events for t in samples if first + left <= t.committed < first + right
            )
            backlog += offered_window - completed_window
            windows.append(
                {
                    "start_s": left,
                    "duration_s": right - left,
                    "offered_events": offered_window,
                    "committed_events": completed_window,
                    "outstanding_events": backlog,
                    "committed_turns": sum(
                        t.turns for t in samples if first + left <= t.committed < first + right
                    ),
                }
            )
    unique_speech = {
        event.text for row in batch.calls for event in row.call.events if event.kind == "turn"
    }
    in_window = sum(t.events for t in samples if t.committed <= end)
    tail_growth = (
        (windows[-1]["outstanding_events"] - windows[-4]["outstanding_events"])
        / sum(window["duration_s"] for window in windows[-3:])
        if len(windows) >= 4
        else None
    )
    return {
        "target_turns_per_s": target,
        "recovery_target_turns_per_s": 463.0 if recover else None,
        "malformed_records": len(batch.dead_letters),
        "rejected_records": result.counters["rejected"],
        "offered_turns_per_s": sum(lengths) / seconds if target else None,
        "turns_per_s": sum(lengths) / max(duration, 0.001),
        "dispatch_to_drain_turns_per_s": sum(lengths) / max(last - first, 0.001),
        "committed_events_by_offer_end": in_window,
        "expected_events": expected,
        "committed_events": committed,
        "event_accounting_exact": committed == expected,
        "calls": len(batch.calls),
        "turns": sum(lengths),
        "unique_turn_texts": len(unique_speech),
        "distinct_event_counts_per_call": auxiliary,
        "seconds": duration,
        "input_parse_s": staged - start,
        "admission_s": result.admission_seconds,
        "worker_startup_s": result.startup_seconds,
        "warm_turns_per_s": sum(t.turns for t in samples if t.committed < end) / seconds
        if prestart and target
        else None,
        "tail_backlog_growth_events_per_s": tail_growth,
        "drain_after_offers_s": max(0.0, last - end),
        "commit_ms": result.latency_ms,
        "queue_ms": latency_summary([(t.started - t.offer) * 1000 for t in samples]),
        "processing_ms": latency_summary([(t.ready - t.started) * 1000 for t in samples]),
        "write_wait_ms": latency_summary([(t.committed - t.ready) * 1000 for t in samples]),
        "queue_peak": result.queue_peak,
        "queue_capacity": settings.workers * settings.capacity,
        "attempt_failures": result.attempts_failed,
        "ledger": result.counters,
        "incomplete": sum(not row.complete for row in result.results),
        "review_calls": sum(row.status.value == "REVIEW" for row in result.results),
        "windows": windows,
        "workers": settings.workers,
        "mode": settings.mode,
    } | usage


def profile(blob: bytes, cpu: CpuAudit) -> list[dict[str, Any]]:
    batch = load_bytes(blob, ".jsonl")
    profiler = cProfile.Profile()
    with TemporaryDirectory() as directory:
        store = Store(Path(directory) / "profile.db")
        try:
            jobs = [store.job(row, "profile") for row in batch.calls[:18]]
            store.register("profile", jobs, [])
            with profiler:
                for job in jobs:
                    store.attempt(job, 1)
                    work = cpu(job.item)
                    store.finish(
                        [
                            Finished(
                                job, work.result(), trace=work.trace, projections=work.projections
                            )
                        ]
                    )
        finally:
            store.close()
    stats = pstats.Stats(profiler)
    ranked = sorted(cast(Any, stats).stats.items(), key=lambda p: p[1][3], reverse=True)[:20]
    return [
        {
            "file": Path(key[0]).name,
            "function": key[2],
            "calls": value[1],
            "seconds_cumulative": value[3],
        }
        for key, value in ranked
    ]


def environment() -> dict[str, Any]:
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
        )
        head = revision.stdout.strip()
    except OSError:
        head = ""
    return {
        "machine": platform.machine(),
        "cpu": platform.processor(),
        "physical_cpus": psutil.cpu_count(logical=False),
        "logical_cpus": psutil.cpu_count(),
        "ram_gib": psutil.virtual_memory().total / 2**30,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "head": head,
        "seed": SEED,
    }


LOADS: tuple[tuple[str, float, int, Literal["thread", "process"], bool], ...] = (
    ("average", 46.3, 2, "thread", False),
    ("peak", 463.0, 2, "thread", False),
    ("above_peak", 620.0, 2, "thread", False),
    ("burst", 463.0, 2, "thread", True),
    ("peak_one_worker", 463.0, 1, "thread", False),
    ("peak_process", 463.0, 4, "process", False),
    ("above_process", 620.0, 4, "process", False),
    ("headroom_process", 730.0, 4, "process", False),
    ("saturation_process", 900.0, 4, "process", False),
    ("overload_recovery", 1550.0, 4, "process", False),
    ("burst_process", 463.0, 4, "process", True),
)


async def experiment(
    model: Model,
    mode: str,
    *,
    seconds: int,
    trials: int,
    include: set[str] | None = None,
    warm: bool = False,
    phase4_control: bool = False,
    malformed: bool = False,
) -> dict[str, Any]:
    model.cache_size = 0
    model.fast_vectorization = mode != "baseline"
    policy = select_policy(None)
    cpu = CpuAudit(
        policy,
        model,
        trace_monitors=True,
        project_in_worker=mode != "baseline",
        contextual_triage=not phase4_control and mode != "baseline",
    )
    catalog = workload(max(120, int(1050 * seconds / 26)))
    measured: dict[str, list[dict[str, Any]]] = {}
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        for i in range(trials):
            for name, rate, workers, backend, burst in LOADS:
                if include is not None and name not in include:
                    continue
                if (mode == "baseline" and name != "peak") or (i and name == "peak_one_worker"):
                    continue
                settings = Settings(workers=workers, mode=backend)
                value = await measure(
                    folder / f"{name}-{i}.db",
                    catalog,
                    cpu,
                    settings,
                    rate,
                    seconds,
                    burst,
                    prestart=warm and backend == "process",
                    malformed=malformed,
                    recover=name == "overload_recovery",
                )
                measured.setdefault(name, []).append(value)
                print(
                    f"{mode} {name} trial {i + 1}: {value['turns_per_s']:.1f} turns/s total"
                    f", warm {value['warm_turns_per_s']}",
                    flush=True,
                )
    return {
        "environment": environment(),
        "model": model.version,
        "policy": policy.sha256,
        "prestarted": warm,
        "phase4_control": phase4_control,
        "trials": measured,
        "profile": profile(catalog, cpu),
        "semantics": "Complete local batch pipeline. Commit latency starts at scheduled offer. "
        "Worker caches disabled. 10-second buckets include tool events. RSS sums process RSS.",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=45, choices=range(10, 121), metavar="10–120")
    parser.add_argument("--trials", type=int, default=2, choices=(1, 2, 3))
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--phase4-control", action="store_true")
    parser.add_argument("--malformed", action="store_true")
    parser.add_argument("--scenario", choices=[row[0] for row in LOADS], action="append")
    args = parser.parse_args()
    measured = asyncio.run(
        experiment(
            Model.load(args.model),
            "baseline" if args.baseline else "candidate",
            seconds=args.seconds,
            trials=args.trials,
            include=set(args.scenario) if args.scenario else None,
            warm=args.warm,
            phase4_control=args.phase4_control,
            malformed=args.malformed,
        )
    )
    args.output.write_text(json.dumps(measured, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
