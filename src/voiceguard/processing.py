"""Bounded async call lanes, optional killable child workers, and WAL checkpoints."""

import asyncio
import math
import multiprocessing as mp
from collections.abc import Sequence
from dataclasses import dataclass, replace
from multiprocessing.process import BaseProcess
from statistics import median
from time import perf_counter
from typing import Literal, Protocol

from .hybrid import CpuAudit, Work, with_judge
from .ingest import Batch, CallInput
from .judge import Judge
from .models import Evidence
from .store import Finished, Job, Store
from .verdict import HybridResult, Signal


@dataclass(frozen=True, slots=True)
class Settings:
    workers: int = 2
    capacity: int = 8
    mode: Literal["thread", "process"] = "thread"
    timeout: float = 5.0
    attempts: int = 3
    judge_high: bool = False
    # Zero is a closed-loop capacity run. Positive values pace offers in a benchmark.
    calls_per_second: float = 0

    def __post_init__(self) -> None:
        if not 1 <= self.workers <= 16 or not 1 <= self.capacity <= 128:
            raise ValueError("invalid worker or queue limit")
        if not 0.05 <= self.timeout <= 120 or not 1 <= self.attempts <= 5:
            raise ValueError("invalid timeout or attempt limit")
        if not 0 <= self.calls_per_second <= 100_000:
            raise ValueError("invalid arrival rate")


@dataclass(frozen=True, slots=True)
class Timing:
    offer: float
    started: float
    ready: float
    committed: float
    events: int
    turns: int


@dataclass(slots=True)
class ProcessingReport:
    results: list[HybridResult]
    counters: dict[str, int]
    queue_peak: int
    latency_ms: dict[str, float]
    elapsed: float
    attempts_failed: int
    committed: tuple[str, ...] = ()
    commit_samples_ms: tuple[float, ...] = ()
    timings: tuple[Timing, ...] = ()
    admission_seconds: float = 0.0
    startup_seconds: float = 0.0


class Pipe(Protocol):
    def send(self, obj: object) -> None: ...
    def recv(self) -> object: ...
    def poll(self, timeout: float = 0.0) -> bool: ...
    def close(self) -> None: ...


def child(conn: Pipe, cpu: CpuAudit) -> None:
    try:
        conn.send("ready")
        while True:
            item = conn.recv()
            if not isinstance(item, CallInput):
                return
            try:
                conn.send(("done", cpu(item, publish=lambda work: conn.send(("base", work)))))
            except Exception:
                conn.send(("done", cpu.failed(item.ref, "worker_failed")))
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        conn.close()


class ProcessLane:
    def __init__(self, cpu: CpuAudit):
        self.cpu = cpu
        self.conn: Pipe | None = None
        self.process: BaseProcess | None = None

    def close(self) -> None:
        if self.conn:
            self.conn.close()
            self.conn = None
        if self.process:
            if self.process.pid is not None:
                if self.process.is_alive():
                    self.process.terminate()
                self.process.join(1)
                if self.process.is_alive():
                    self.process.kill()
                    self.process.join()
            self.process.close()
            self.process = None

    def start(self) -> None:
        if self.conn is not None:
            return
        try:
            ctx = mp.get_context("spawn")
            parent, remote = ctx.Pipe()
            self.conn = parent
            self.process = ctx.Process(target=child, args=(remote, self.cpu), daemon=True)
            try:
                self.process.start()
            finally:
                remote.close()
            if not parent.poll(25) or parent.recv() != "ready":
                raise TimeoutError
        except Exception:
            self.close()
            raise

    def run(self, item: CallInput, timeout: float) -> Work:
        partial: Work | None = None
        try:
            self.start()
            active = self.conn
            assert active is not None
            deadline = perf_counter() + timeout
            active.send(item)
            while active.poll(max(0, deadline - perf_counter())):
                result = active.recv()
                if (
                    not isinstance(result, tuple)
                    or len(result) != 2
                    or not isinstance(result[1], Work)
                ):
                    raise ValueError("invalid worker response")
                stage = result[0]
                work: Work = result[1]
                if stage == "base":
                    partial = work
                elif stage == "done":
                    if partial and not work.audited:
                        work.signals.extend(partial.signals)
                    return work
                else:
                    raise ValueError("invalid worker stage")
            raise TimeoutError
        except (TimeoutError, EOFError, OSError, ValueError) as exc:
            self.close()
            if partial:
                code = "worker_timeout" if isinstance(exc, TimeoutError) else "worker_failed"
                partial.issues.append(Evidence(reason=code))
                return replace(partial, audited=False)
            raise


def partition(call_key: str, workers: int) -> int:
    return int(call_key[:16], 16) % workers


def latency_summary(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {name: 0.0 for name in ("p50", "p95", "p99")}
    ordered = sorted(samples)
    return {
        "p50": median(ordered),
        "p95": ordered[math.ceil(len(ordered) * 0.95) - 1],
        "p99": ordered[math.ceil(len(ordered) * 0.99) - 1],
    }


async def process(
    batch: Batch,
    store: Store,
    cpu: CpuAudit,
    settings: Settings,
    *,
    judge: Judge | None = None,
    retry: bool = False,
    schedule: Sequence[float] | None = None,
    prestart: bool = False,
) -> ProcessingReport:
    start = perf_counter()
    if schedule is not None and (
        len(schedule) != len(batch.calls)
        or any(not math.isfinite(t) or t < 0 for t in schedule)
        or any(a > b for a, b in zip(schedule, schedule[1:], strict=False))
    ):
        raise ValueError("invalid arrival schedule")
    version = cpu.version(judge, settings.judge_high)
    source = store.identify(["source", batch.source, version])
    jobs = [store.job(item, version) for item in batch.calls]
    waiting, _, output = store.register(source, jobs, batch.dead_letters, retry=retry)
    admitted = perf_counter()
    lanes: list[asyncio.Queue[tuple[Job, float] | None]] = [
        asyncio.Queue(maxsize=settings.capacity) for _ in range(settings.workers)
    ]
    completed: asyncio.Queue[tuple[Finished, float, float, float] | None] = asyncio.Queue(
        maxsize=settings.capacity * settings.workers
    )
    peak = failed_attempts = 0
    latencies: list[float] = []
    newly_committed: list[str] = []
    timings: list[Timing] = []
    schedule_by_id = (
        dict(zip((j.id for j in jobs), schedule, strict=True)) if schedule is not None else {}
    )

    async def producer() -> None:
        nonlocal peak
        arrival = perf_counter()
        for index, job in enumerate(waiting):
            if schedule is not None:
                target = arrival + schedule_by_id[job.id]
                await asyncio.sleep(max(0, target - perf_counter()))
            elif settings.calls_per_second:
                target = arrival + index / settings.calls_per_second
                await asyncio.sleep(max(0, target - perf_counter()))
            else:
                target = perf_counter()
            queue = lanes[partition(job.call_key, settings.workers)]
            await queue.put((job, target))
            peak = max(peak, sum(lane.qsize() for lane in lanes))
        for queue in lanes:
            await queue.put(None)

    async def worker(
        queue: asyncio.Queue[tuple[Job, float] | None], lane: ProcessLane | None
    ) -> None:
        nonlocal failed_attempts
        try:
            while (entry := await queue.get()) is not None:
                job, arrival = entry
                started = perf_counter()
                code: str | None = "attempt_budget_exhausted"
                work = cpu.failed(job.item.ref, "attempt_budget_exhausted")
                known: list[Signal] = []
                while (attempt := store.attempt(job, settings.attempts)) is not None:
                    try:
                        if lane:
                            work = await asyncio.to_thread(lane.run, job.item, settings.timeout)
                        else:
                            # Tier-0 regex has a native deadline. Process mode forcibly stops a
                            # blocked worker; a Python thread is allowed to finish cooperatively.
                            computation = asyncio.create_task(asyncio.to_thread(cpu, job.item))
                            try:
                                work = await asyncio.wait_for(
                                    asyncio.shield(computation), settings.timeout
                                )
                            except TimeoutError:
                                # Keep timed-out threads in their lane until they stop. Retain any
                                # confirmed evidence they already computed; the attempt still failed.
                                late = await computation
                                late.issues.append(Evidence(reason="worker_timeout"))
                                work = late
                        code = next(
                            (
                                issue.reason
                                for issue in work.issues
                                if issue.reason.startswith("detector_failed:")
                                or issue.reason
                                in {
                                    "worker_failed",
                                    "worker_timeout",
                                    "tier1_failed",
                                    "normalization_failed",
                                    "pii_scan_failed",
                                    "split_pii_scan_failed",
                                    "projection_failed",
                                }
                            ),
                            None,
                        )
                    except TimeoutError:
                        code = "worker_timeout"
                        work = cpu.failed(job.item.ref, code)
                    except Exception:
                        code = "worker_failed"
                        work = cpu.failed(job.item.ref, code)
                    if code is None:
                        break
                    known.extend(signal for signal in work.signals if signal.confirmed)
                    failed_attempts += 1
                    if attempt < settings.attempts:
                        await asyncio.sleep(0.025 * 2 ** (attempt - 1))
                if known:
                    work.signals.extend(known)
                result = await with_judge(
                    job.item, work, judge if code is None else None, high=settings.judge_high
                )
                ready = perf_counter()
                await completed.put(
                    (
                        Finished(
                            job,
                            result,
                            code,
                            (perf_counter() - arrival) * 1000,
                            work.trace,
                            work.projections,
                        ),
                        arrival,
                        started,
                        ready,
                    )
                )
        finally:
            if lane:
                lane.close()
        await completed.put(None)

    async def writer() -> None:
        finished_workers = 0
        while finished_workers < settings.workers:
            group = []
            item = await completed.get()
            for index in range(32):
                if item is None:
                    finished_workers += 1
                else:
                    group.append(item)
                if completed.empty() or index == 31:
                    break
                item = completed.get_nowait()
            if group:
                store.finish([entry[0] for entry in group])
                committed = perf_counter()
                for done, arrival, started, ready in group:
                    output[done.job.id] = done.result
                    newly_committed.append(done.job.id)
                    latencies.append(1000 * (committed - arrival))
                    timings.append(
                        Timing(
                            arrival,
                            started,
                            ready,
                            committed,
                            len(done.job.item.call.events),
                            sum(event.kind == "turn" for event in done.job.item.call.events),
                        )
                    )

    processes = [ProcessLane(cpu) if settings.mode == "process" else None for _ in lanes]
    startup_seconds = 0.0
    try:
        if prestart and waiting and settings.mode == "process":
            # Wait for all handshakes before starting the offer clock. Drain the
            # starters even on cancellation so a child cannot outlive cleanup.
            warming = asyncio.gather(
                *(asyncio.to_thread(lane.start) for lane in processes if lane),
                return_exceptions=True,
            )
            try:
                failures = await asyncio.shield(warming)
            except asyncio.CancelledError:
                await warming
                raise
            for failure in failures:
                if isinstance(failure, BaseException):
                    raise failure
            startup_seconds = perf_counter() - admitted
        async with asyncio.TaskGroup() as group:
            group.create_task(producer())
            group.create_task(writer())
            for queue, lane in zip(lanes, processes, strict=True):
                group.create_task(worker(queue, lane))
    finally:
        for lane in processes:
            if lane:
                lane.close()

    # Rebase only the output reference on identical calls received in other batch positions.
    results = [output[job.id].model_copy(update={"call_ref": job.item.ref}) for job in jobs]
    return ProcessingReport(
        results,
        store.counts(),
        peak,
        latency_summary(latencies),
        perf_counter() - start,
        failed_attempts,
        tuple(newly_committed),
        tuple(latencies),
        tuple(timings),
        admitted - start,
        startup_seconds,
    )
