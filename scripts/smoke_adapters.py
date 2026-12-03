"""Opt-in smoke checks against disposable local services."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from voiceguard.adapters import KafkaAdapter, PostgresStore, RedisState
from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load
from voiceguard.operations import calls, detail, review, violations
from voiceguard.processing import Settings, process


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
            results["postgres"] = (
                "migration, pseudonymous identifiers, duplicate registration, query and review"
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
            results["redis"] = "atomic stale-write rejection, versioned recovery read and TTL"
        finally:
            await redis.close()
    if bootstrap := os.getenv("VOICEGUARD_SMOKE_KAFKA"):
        from confluent_kafka import OFFSET_BEGINNING, Consumer, TopicPartition
        from confluent_kafka.admin import AdminClient, NewTopic

        topic = "voiceguard-smoke-" + uuid4().hex[:12]
        group = topic + "-group"
        admin = AdminClient({"bootstrap.servers": bootstrap})
        await asyncio.to_thread(admin.create_topics([NewTopic(topic, 1, 1)])[topic].result, 10)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            ref = uuid4().hex + ".jsonl"
            (root / ref).write_bytes(
                Path("data/sample_calls.jsonl").read_bytes().splitlines()[0] + b"\n"
            )
            committed = []

            async def ingest(data, kind):
                from voiceguard.ingest import load_bytes
                from voiceguard.store import Store

                store = Store(root / "kafka.db")
                try:
                    audit = await process(load_bytes(data, "." + kind), store, cpu, Settings())
                    committed.append(len(audit.results))
                    return {"durable": True}
                finally:
                    store.close()

            adapter = KafkaAdapter.connect(bootstrap, topic, group, root, ingest)
            try:
                await asyncio.to_thread(adapter.publish, "c" * 64, ref)
                deadline = monotonic() + 15
                result = None
                while monotonic() < deadline:
                    await asyncio.sleep(0.3)
                    if committed:
                        break
                assert committed == [1], committed
            finally:
                await adapter.close()
            check = Consumer(
                {"bootstrap.servers": bootstrap, "group.id": group, "enable.auto.commit": False}
            )
            try:
                result = check.committed([TopicPartition(topic, 0, OFFSET_BEGINNING)], timeout=5)
                assert result[0].offset == 1, result
            finally:
                check.close()
            results["kafka"] = "published immutable spool reference, audited and committed offset"
    if not results:
        raise SystemExit("configure a local smoke service")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
