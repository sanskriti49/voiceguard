"""Opt-in smoke checks against disposable local services."""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from voiceguard.adapters import KafkaAdapter, PostgresStore, RedisState
from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load
from voiceguard.operations import calls, detail, review, review_queue, violations
from voiceguard.processing import Settings, process
from voiceguard.store import Finished, Store


async def main() -> None:
    results = {}
    batch = load(Path("data/sample_calls.jsonl"))
    cpu = CpuAudit(select_policy(None))
    if dsn := os.getenv("VOICEGUARD_SMOKE_POSTGRES"):
        store = PostgresStore(dsn)
        try:
            job = store.job(batch.calls[1], cpu.version(None, False))
            first = await process(batch, store, cpu, Settings())
            second = await process(batch, store, cpu, Settings())
            assert first.results == second.results and calls(store, 5, 0)["total"] == 3
            item = detail(store, job.id)
            assert item and item["findings"]
            action = review(store, item["findings"][0]["id"], "smoke", "confirm", "review call")
            assert action and violations(store, limit=10, offset=0, status="confirm")["total"] == 1
            with TemporaryDirectory() as directory:
                sqlite = Store(Path(directory) / "parity.db")
                try:
                    parity = await process(batch, sqlite, cpu, Settings())
                    assert parity.results == first.results
                    review(
                        sqlite,
                        detail(sqlite, sqlite.job(batch.calls[1], cpu.version(None, False)).id)[
                            "findings"
                        ][0]["id"],
                        "smoke",
                        "confirm",
                        "review call",
                    )
                    assert (
                        review_queue(sqlite, limit=1, offset=0)["total"]
                        == review_queue(store, limit=1, offset=0)["total"]
                    )
                finally:
                    sqlite.close()
            fault = replace(
                batch.calls[0],
                call=batch.calls[0].call.model_copy(
                    update={"call_id": "phase4-rollback-" + uuid4().hex}
                ),
            )
            probe = store.job(fault, cpu.version(None, False))
            store.register("transaction-probe", [probe], [])
            evidence = Finished(probe, cpu(fault).result())
            try:
                with store.tx():
                    store.finish([evidence])
                    raise RuntimeError("fixture interruption")
            except RuntimeError as exc:
                assert str(exc) == "fixture interruption"
            assert (
                store.conn.execute("SELECT state FROM jobs WHERE id=?", (probe.id,)).fetchone()[0]
                == "pending"
            )
            assert not store.conn.execute(
                "SELECT 1 FROM events WHERE job_id=?", (probe.id,)
            ).fetchone()
            store.finish([evidence])
            assert detail(store, probe.id) is not None
            results["postgres"] = (
                "SQLite verdict parity, duplicate admission, review, interrupted transaction rollback and recovery"
            )
        finally:
            store.close()
    if url := os.getenv("VOICEGUARD_SMOKE_REDIS"):
        redis = RedisState.connect(url, 10)
        try:
            await redis.ping()
            stream = uuid4().hex
            state = {
                "schema": 1,
                "policy": "fixture",
                "watermark": 4,
                "monitors": {"CHECK": {"count": 1}},
            }
            assert await redis.write(stream, state)
            assert not await redis.write(stream, state | {"watermark": 2})
            assert await redis.read(stream, "fixture") == state
            assert await redis.read(stream, "other") is None
            assert await redis.client.ttl("voiceguard:monitor:v1:" + stream) > 0
            await asyncio.gather(
                redis.write(stream, state | {"watermark": 7}),
                redis.write(stream, state | {"watermark": 9}),
            )
            latest = await redis.read(stream, "fixture")
            assert latest and latest["watermark"] == 9
            await redis.client.expire("voiceguard:monitor:v1:" + stream, 1)
            await asyncio.sleep(1.15)
            assert await redis.read(stream, "fixture") is None
            results["redis"] = (
                "competing atomic updates converge on newest watermark, stale write rejection, TTL expiry"
            )
        finally:
            await redis.close()
    if bootstrap := os.getenv("VOICEGUARD_SMOKE_KAFKA"):
        from confluent_kafka import (
            OFFSET_BEGINNING,
            Consumer,
            KafkaError,
            KafkaException,
            TopicPartition,
        )
        from confluent_kafka.admin import AdminClient, NewTopic

        topic = "voiceguard-smoke-" + uuid4().hex[:12]
        group = topic + "-group"
        admin = AdminClient({"bootstrap.servers": bootstrap})
        creation = admin.create_topics([NewTopic(topic, 1, 1), NewTopic(topic + ".dlq", 1, 1)])
        for future in creation.values():
            await asyncio.to_thread(future.result, 10)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            ref = uuid4().hex + ".jsonl"
            (root / ref).write_bytes(
                Path("data/sample_calls.jsonl").read_bytes().splitlines()[0] + b"\n"
            )
            committed = []

            async def ingest(data, kind):
                from voiceguard.ingest import load_bytes

                store = Store(root / "kafka.db")
                try:
                    audit = await process(load_bytes(data, "." + kind), store, cpu, Settings())
                    committed.append(len(audit.results))
                    return {"durable": True}
                finally:
                    store.close()

            adapter = KafkaAdapter.connect(bootstrap, topic, group, root, ingest)
            check = Consumer(
                {"bootstrap.servers": bootstrap, "group.id": group, "enable.auto.commit": False}
            )

            async def await_offset(expected):
                deadline = monotonic() + 22
                offset = None
                while monotonic() < deadline:
                    try:
                        offsets = await asyncio.to_thread(
                            check.committed, [TopicPartition(topic, 0, OFFSET_BEGINNING)], timeout=3
                        )
                        offset = offsets[0].offset
                    except KafkaException as exc:
                        if exc.args[0].code() not in {
                            KafkaError.NOT_COORDINATOR,
                            KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
                            KafkaError.COORDINATOR_NOT_AVAILABLE,
                        }:
                            raise
                    if offset == expected:
                        return
                    await asyncio.sleep(0.3)
                raise AssertionError((expected, offset))

            try:
                await asyncio.to_thread(adapter.publish, "c" * 64, ref)
                await asyncio.to_thread(
                    adapter.send, topic, "c" * 64, {"input": ref, "checksum": "0" * 64}
                )
                await await_offset(2)
                assert committed == [1]
                check.assign([TopicPartition(topic + ".dlq", 0, OFFSET_BEGINNING)])
                dlq = await asyncio.to_thread(check.poll, 8)
                assert dlq is not None and dlq.error() is None
                assert json.loads(dlq.value()) == {
                    "code": "audit_failed",
                    "offset": 1,
                    "partition": 0,
                }
                check.unassign()

                async def unavailable(_raw, _kind):
                    raise OSError("simulated storage outage")

                adapter.handle = unavailable
                await asyncio.to_thread(adapter.publish, "c" * 64, ref)
                assert adapter.task is not None
                await asyncio.wait_for(adapter.task, 15)
                assert not adapter.ready and committed == [1]
                await await_offset(2)
                await adapter.close()
                adapter = KafkaAdapter.connect(bootstrap, topic, group, root, ingest)
                await await_offset(3)
                assert committed == [1, 1]
                ledger = Store(root / "kafka.db")
                try:
                    assert ledger.counts()["audited"] == 1
                finally:
                    ledger.close()
            finally:
                check.close()
                await adapter.close()
            results["kafka"] = (
                "bad checksum went to sanitized DLQ; storage outage retained offset; consumer restart replayed idempotently"
            )
    if not results:
        raise SystemExit("configure a local smoke service")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
