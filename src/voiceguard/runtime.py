"""Service orchestration and durable acknowledgement boundaries."""

import asyncio
import json
import logging
from collections import Counter, deque
from contextlib import AbstractContextManager, AsyncExitStack, nullcontext
from dataclasses import replace
from functools import cached_property
from pathlib import Path
from time import monotonic, perf_counter
from typing import Any

from prometheus_client import CollectorRegistry, Gauge, Histogram, generate_latest
from prometheus_client import Counter as PromCounter

from .config import ServiceConfig
from .hybrid import CpuAudit, with_judge
from .ingest import load_bytes
from .judge import Decision, HttpJudge, Judge, Question
from .learning import Model
from .operations import drift, review_queue, summary
from .policy import Policy
from .processing import Settings, latency_summary, process
from .store import Finished, Store, coordinator
from .streaming import FinishMessage, LiveCall, Message, Start, StreamError

log = logging.getLogger("voiceguard.service")


def emit(code: str, **fields: object) -> None:
    log.info(
        json.dumps({"component": "voiceguard", "event": code, **fields}, separators=(",", ":"))
    )


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.events = PromCounter(
            "voiceguard_events_total", "Committed input events", registry=self.registry
        )
        self.calls = PromCounter(
            "voiceguard_calls_total",
            "Committed calls by result",
            ["outcome"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "voiceguard_audit_seconds", "Audit wall time", registry=self.registry
        )
        self.depth = Gauge(
            "voiceguard_queue_depth", "Pending ledger and reorder queue", registry=self.registry
        )
        self.dlq = Gauge("voiceguard_dlq", "Terminal dead letters", registry=self.registry)
        self.judge = PromCounter(
            "voiceguard_judge_requests_total", "Adjudications", ["result"], registry=self.registry
        )
        self.failures = PromCounter(
            "voiceguard_pipeline_failures_total",
            "Operational failures",
            ["component"],
            registry=self.registry,
        )
        self.window: deque[tuple[float, int]] = deque(maxlen=10_000)


class ObservedJudge:
    def __init__(self, provider: Judge, metrics: Metrics):
        self.provider = provider
        self.version = provider.version
        self.metrics = metrics

    async def decide(self, question: Question) -> Decision | None:
        decision = await self.provider.decide(question)
        self.metrics.judge.labels("responded" if decision else "unavailable").inc()
        return decision


class Runtime:
    def __init__(self, cfg: ServiceConfig, policy: Policy):
        self.cfg = cfg
        model = Model.load(Path(cfg.model)) if cfg.model else None
        self.cpu = CpuAudit(
            policy,
            model,
            asr_min=cfg.asr_min,
            silence_ms=cfg.silence_ms,
            flag_interruptions=cfg.flag_interruptions,
            max_turn_ms=cfg.max_turn_ms,
            trace_monitors=True,
        )
        self.metrics = Metrics()
        self.streams: dict[str, LiveCall] = {}
        self.stream_locks = tuple(asyncio.Lock() for _ in range(64))
        self.batch_lock = asyncio.Lock()
        self.settings = Settings(
            workers=cfg.workers, capacity=cfg.queue, mode=cfg.mode, timeout=cfg.timeout
        )
        self.store: Store
        self.http: HttpJudge | None = None
        self.judge: Judge | None = None
        self.redis: Any = None
        self.kafka: Any = None
        self.ws = 0

    async def open(self, stack: AsyncExitStack) -> None:
        lock: AbstractContextManager[None] = nullcontext()
        if self.cfg.postgres_dsn is not None:
            from .adapters import PostgresStore

            self.store = PostgresStore(self.cfg.postgres_dsn.get_secret_value())
        else:
            path = Path(self.cfg.database).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            lock = coordinator(path)
            stack.enter_context(lock)
            self.store = Store(path)
        stack.callback(self.store.close)
        if self.cfg.enable_judge:
            self.http = HttpJudge.from_environment()
            self.judge = ObservedJudge(self.http, self.metrics)
            stack.push_async_callback(self.http.close)
        if self.cfg.redis_url is not None:
            from .adapters import RedisState

            self.redis = RedisState.connect(
                self.cfg.redis_url.get_secret_value(), self.cfg.redis_ttl_seconds
            )
            stack.push_async_callback(self.redis.close)
        if self.cfg.kafka_bootstrap is not None and self.cfg.kafka_spool:
            from .adapters import KafkaAdapter

            self.kafka = KafkaAdapter.connect(
                self.cfg.kafka_bootstrap,
                self.cfg.kafka_topic,
                self.cfg.kafka_group,
                Path(self.cfg.kafka_spool),
                self.batch,
                lambda call_id: self.store.identify(["call", call_id]),
            )
            stack.push_async_callback(self.kafka.close)
        task = asyncio.create_task(self.expire())
        stack.push_async_callback(self.stop, task)

    @staticmethod
    async def stop(task: asyncio.Task[None]) -> None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def expire(self) -> None:
        while True:
            await asyncio.sleep(min(1.0, self.cfg.idle_seconds / 2))
            for key, call in list(self.streams.items()):
                lock = self.stream_lock(key)
                if lock.locked():
                    continue
                async with lock:
                    if self.streams.get(key) is not call:
                        continue
                    if monotonic() - call.touched < self.cfg.idle_seconds:
                        continue
                    if not call.call.events:
                        self.streams.pop(key, None)
                        continue
                    try:
                        await self.persist(key, call, call.watermark, interrupted=True)
                    except Exception:
                        self.metrics.failures.labels("idle_finalize").inc()
            self.update_gauges()

    def stream_lock(self, key: str) -> asyncio.Lock:
        return self.stream_locks[int(key[:4], 16) % len(self.stream_locks)]

    async def batch(self, blob: bytes, form: str) -> dict[str, Any]:
        if self.batch_lock.locked():
            raise StreamError("batch_busy", 429)
        if len(blob) > self.cfg.max_request_bytes:
            raise StreamError("request_too_large", 413)
        async with self.batch_lock:
            batch = await asyncio.to_thread(load_bytes, blob, "." + form)
            before = self.store.counts()["audited"]
            actual = await process(batch, self.store, self.cpu, self.settings, judge=self.judge)
            version = self.cpu.version(self.judge, False)
            entries = []
            for item, result in zip(batch.calls, actual.results, strict=True):
                entries.append(
                    {
                        "id": self.store.job(item, version).id,
                        "status": result.status.value,
                        "complete": result.complete,
                        "findings": len(result.findings),
                    }
                )
            count = max(0, actual.counters["audited"] - before)
            committed_ids = set(actual.committed)
            for item, entry in zip(batch.calls, entries, strict=True):
                audit_id = str(entry["id"])
                if audit_id in committed_ids:
                    committed_ids.remove(audit_id)
                    self.metrics.events.inc(len(item.call.events))
                    self.metrics.calls.labels(entry["status"]).inc()
            for duration in actual.commit_samples_ms:
                self.metrics.latency.observe(duration / 1000)
            if actual.attempts_failed:
                self.metrics.failures.labels("batch_worker").inc(actual.attempts_failed)
            self.metrics.window.append((monotonic(), count))
            self.metrics.depth.set(actual.queue_peak)
            self.metrics.dlq.set(actual.counters["dead_lettered"])
            emit("batch_committed", calls=len(entries), rejected=len(batch.dead_letters))
            return {
                "items": entries,
                "rejected": [d.model_dump(mode="json") for d in batch.dead_letters],
                "latency_ms": actual.latency_ms,
                "queue_peak": actual.queue_peak,
                "counters": actual.counters,
                "durable": True,
            }

    @cached_property
    def stream_version(self) -> str:
        return self.cpu.version(self.judge, False) + "/stream/v1"

    def receipt(self, key: str, *, call_id: str | None = None) -> dict[str, Any] | None:
        row = self.store.conn.execute(
            "SELECT r.job_id,r.watermark,j.result,j.call_key FROM stream_receipts r JOIN jobs j ON j.id=r.job_id "
            "WHERE r.stream_key=?",
            (key,),
        ).fetchone()
        if row:
            job, watermark, raw, call_key = row
            if call_id is not None and self.store.identify(["call", call_id]) != call_key:
                raise StreamError("stream_metadata_conflict")
            return {
                "state": "finalized",
                "durable": True,
                "watermark": watermark,
                "result": summary(job, raw, None, None),
            }
        return None

    async def stream(self, principal: str, message: Message) -> dict[str, Any]:
        key = self.store.identify(["stream", self.stream_version, principal, message.stream])
        async with self.stream_lock(key):
            if receipt := self.receipt(
                key, call_id=message.call_id if isinstance(message, Start) else None
            ):
                if isinstance(message, FinishMessage) and message.watermark != receipt["watermark"]:
                    raise StreamError("missing_sequence")
                if isinstance(message, (Start, FinishMessage)):
                    return receipt
                raise StreamError("late_event")
            if isinstance(message, Start):
                active = self.streams.get(key)
                if active and active.start != message:
                    raise StreamError("stream_metadata_conflict")
                if not active:
                    if len(self.streams) >= self.cfg.max_streams:
                        raise StreamError("stream_capacity", 429)
                    active = LiveCall(message, self.cpu, self.cfg.reorder_window)
                    self.streams[key] = active
                active.touched = monotonic()
                reply: dict[str, Any] = {
                    "state": "ready",
                    "durable": False,
                    "watermark": active.watermark,
                }
                if self.redis:
                    try:
                        checkpoint = await self.redis.read(key, self.cpu.policy.sha256)
                        if checkpoint and checkpoint["watermark"] > active.watermark:
                            reply["replay_through"] = checkpoint["watermark"]
                            active.recovery = (checkpoint["watermark"], checkpoint["monitors"])
                    except Exception:
                        self.metrics.failures.labels("redis").inc()
                return reply
            active = self.streams.get(key)
            if not active:
                raise StreamError("start_or_replay_required", 404)
            if isinstance(message, FinishMessage):
                return await self.persist(key, active, message.watermark)
            applying = asyncio.create_task(asyncio.to_thread(active.offer, message.event))
            try:
                status = await asyncio.shield(applying)
            except asyncio.CancelledError:
                # The thread still owns mutable stream state until it exits.
                while not applying.done():
                    try:
                        await asyncio.shield(applying)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not applying.cancelled():
                    applying.exception()
                raise
            if self.redis:
                try:
                    await self.redis.project(key, active)
                except Exception:
                    self.metrics.failures.labels("redis").inc()
            # Gauges need ledger-wide counts. They refresh in the expiry loop and on
            # scrape, never per event: a full ledger scan here would bound stream rate.
            provisional = active.snapshot().result()
            return {
                "state": status,
                "durable": False,
                "watermark": active.watermark,
                "buffered": len(active.pending),
                "status": provisional.status.value,
                "findings": [f.model_dump(mode="json") for f in provisional.findings[:48]],
                "complete": False,
            }

    async def persist(
        self,
        key: str,
        live: LiveCall,
        watermark: int,
        *,
        interrupted: bool = False,
    ) -> dict[str, Any]:
        item, work = live.finish(watermark, interrupted=interrupted)
        t = perf_counter()
        result = await with_judge(
            item,
            replace(work, signals=list(work.signals), issues=list(work.issues)),
            self.judge,
            high=False,
        )
        job = self.store.job(item, self.stream_version)
        with self.store.tx():
            waiting, _, _ = self.store.register(key, [job], [])
            self.store.finish(
                [
                    Finished(
                        job,
                        result,
                        None,
                        (perf_counter() - t) * 1000,
                        tuple(live.trace),
                        work.projections,
                    )
                ]
            )
            self.store.conn.execute(
                "INSERT INTO stream_receipts VALUES(?,?,?)", (key, job.id, live.watermark)
            )
        self.streams.pop(key, None)
        if waiting:
            self.metrics.events.inc(len(item.call.events))
            self.metrics.calls.labels(result.status.value).inc()
            self.metrics.latency.observe(perf_counter() - t)
            self.metrics.window.append((monotonic(), 1))
            emit("stream_committed", events=len(item.call.events), complete=result.complete)
        receipt = self.receipt(key)
        assert receipt is not None
        return receipt

    def update_gauges(self) -> None:
        pending, dead = self.store.backlog()
        self.metrics.depth.set(
            sum(len(stream.pending) for stream in self.streams.values()) + pending
        )
        self.metrics.dlq.set(dead)

    def prometheus(self) -> bytes:
        self.update_gauges()
        return generate_latest(self.metrics.registry)

    def overview(self) -> dict[str, Any]:
        totals = self.store.conn.execute(
            "SELECT json_extract(result,'$.status'),count(*) FROM jobs WHERE state='audited' "
            "AND result IS NOT NULL GROUP BY json_extract(result,'$.status')"
        ).fetchall()
        statuses = dict(totals)
        audited = sum(statuses.values())
        review = review_queue(self.store, limit=0, offset=0)["total"]
        incomplete = self.store.conn.execute(
            "SELECT count(*) FROM jobs WHERE result IS NOT NULL AND "
            "json_extract(result,'$.complete') IN (0,'false')",
        ).fetchone()[0]
        critical = self.store.conn.execute(
            "SELECT count(*) FROM findings WHERE json_extract(payload,'$.severity')='critical'"
        ).fetchone()[0]
        latency = self.store.conn.execute(
            "SELECT elapsed_ms FROM audit_meta WHERE elapsed_ms IS NOT NULL "
            "ORDER BY completed_at DESC LIMIT 500"
        ).fetchall()
        now = monotonic()
        recent = sum(n for tick, n in self.metrics.window if now - tick <= 60)
        rules = self.store.conn.execute(
            "SELECT json_extract(payload,'$.rule_id'),count(*) FROM findings "
            "GROUP BY json_extract(payload,'$.rule_id') ORDER BY count(*) DESC LIMIT 12",
        ).fetchall()
        return {
            "audited": audited,
            "violation_rate": (statuses.get("VIOLATION", 0) + statuses.get("CRITICAL", 0))
            / max(1, audited),
            "critical_findings": critical,
            "incomplete": incomplete,
            "review_backlog": review,
            "calls_last_minute": recent,
            "latency_ms": latency_summary([row[0] for row in latency]),
            "latency_samples": len(latency),
            "policy_version": self.cpu.policy.sha256,
            "model_version": self.cpu.model_version,
            "counters": self.store.counts(),
            "queue_depth": sum(len(s.pending) for s in self.streams.values()),
            "rules": [{"rule": name, "count": count} for name, count in rules],
            "outcomes": dict(Counter(statuses)),
            "drift": drift(self.store, self.cfg.drift),
        }
