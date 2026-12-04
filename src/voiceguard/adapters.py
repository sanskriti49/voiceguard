"""Optional service adapters. Clients are loaded only when enabled."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any

from .ingest import canonical, decode, load_bytes
from .ops_schema import DDL_OPERATIONS
from .store import DDL, Store
from .streaming import LiveCall


def postgres_sql(statement: str) -> str:
    statement = re.sub(
        r"json_extract\(([\w.]+),'\$\.([\w]+)'\)", r"(\1::jsonb ->> '\2')", statement
    )
    statement = statement.replace("instr(", "strpos(").replace("IN (0,'false')", "= 'false'")
    statement = statement.replace("BEGIN IMMEDIATE", "BEGIN").replace("?", "%s")
    if "INSERT OR IGNORE INTO " in statement:
        return (
            statement.replace("INSERT OR IGNORE INTO ", "INSERT INTO ") + " ON CONFLICT DO NOTHING"
        )
    return statement


class PostgresConnection:
    def __init__(self, client: Any):
        self.client = client

    @property
    def in_transaction(self) -> bool:
        return int(self.client.info.transaction_status) != 0

    def execute(self, statement: str, params: Sequence[object] = ()) -> Any:
        return self.client.execute(postgres_sql(statement), params)

    def executemany(self, statement: str, rows: Sequence[Sequence[object]]) -> None:
        with self.client.cursor() as cursor:
            cursor.executemany(postgres_sql(statement), rows)

    def close(self) -> None:
        self.client.close()

    def commit(self) -> None:
        self.client.execute("COMMIT")

    def rollback(self) -> None:
        self.client.execute("ROLLBACK")


class PostgresStore(Store):
    def __init__(self, dsn: str, *, connector: Callable[..., Any] | None = None):
        if connector is None:
            connector = import_module("psycopg").connect
        client = connector(
            dsn, autocommit=True, connect_timeout=4, options="-c statement_timeout=5000"
        )
        self.conn = PostgresConnection(client)
        try:
            if not self.conn.execute("SELECT pg_try_advisory_lock(77137851)").fetchone()[0]:
                raise RuntimeError("postgres_coordinator_busy")
            with self.tx():
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_versions (version INTEGER PRIMARY KEY)"
                )
                version = int(
                    self.conn.execute(
                        "SELECT coalesce(max(version),0) FROM schema_versions"
                    ).fetchone()[0]
                )
                if version > 2:
                    raise ValueError("unsupported database schema")
                base = DDL.replace("BLOB", "BYTEA").replace(
                    "id INTEGER PRIMARY KEY, source TEXT",
                    "id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, source TEXT",
                )
                for revision, sql in ((1, base), (2, DDL_OPERATIONS)):
                    if version < revision:
                        for statement in sql.split(";"):
                            if statement.strip():
                                self.conn.execute(statement)
                        self.conn.execute("INSERT INTO schema_versions VALUES (?)", (revision,))
                self._identity()
        except BaseException:
            self.close()
            raise


class RedisState:
    def __init__(self, client: Any, ttl: int):
        self.client = client
        self.ttl = ttl

    @classmethod
    def connect(cls, url: str, ttl: int) -> "RedisState":
        redis = import_module("redis.asyncio")

        return cls(
            redis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2),
            ttl,
        )

    async def ping(self) -> None:
        if not await self.client.ping():
            raise ConnectionError

    async def read(self, stream_key: str, policy: str) -> dict[str, Any] | None:
        raw = await self.client.get("voiceguard:monitor:v1:" + stream_key)
        if not raw:
            return None
        data = json.loads(raw)
        return dict(data) if data.get("policy") == policy and data.get("schema") == 1 else None

    async def project(self, stream_key: str, call: LiveCall) -> None:
        states = call.monitor_checkpoint()
        await self.write(
            stream_key,
            {
                "schema": 1,
                "policy": call.cpu.policy.sha256,
                "watermark": call.watermark,
                "monitors": states,
            },
        )

    async def write(self, key: str, checkpoint: dict[str, Any]) -> bool:
        watch_error = import_module("redis.exceptions").WatchError

        name = "voiceguard:monitor:v1:" + key
        for _ in range(3):
            try:
                async with self.client.pipeline(transaction=True) as tx:
                    await tx.watch(name)
                    raw = await tx.get(name)
                    before = json.loads(raw) if raw else None
                    if (
                        before
                        and before.get("policy") == checkpoint["policy"]
                        and before["watermark"] > checkpoint["watermark"]
                    ):
                        return False
                    tx.multi()
                    tx.set(name, canonical(checkpoint), ex=self.ttl)
                    await tx.execute()
                    return True
            except watch_error:
                continue
        raise RuntimeError("redis_version_conflict")

    async def close(self) -> None:
        await self.client.aclose()


REPLAY_REF = re.compile(r"^[a-f0-9]{32}\.(json|jsonl|csv)$")
PARTITION = re.compile(r"^[a-f0-9]{64}$")


class KafkaAdapter:
    def __init__(
        self,
        consumer: Any,
        producer: Any,
        topic: str,
        spool: Path,
        handle: Callable[[bytes, str], Awaitable[dict[str, Any]]],
        partition_of: Callable[[str], str] | None = None,
    ):
        self.consumer = consumer
        self.producer = producer
        self.topic = topic
        self.spool = spool.resolve()
        self.handle = handle
        self.partition_of = partition_of
        self.ready = False
        self.stopping = False
        self.task: asyncio.Task[None] | None = None

    @classmethod
    def connect(
        cls,
        bootstrap: str,
        topic: str,
        group: str,
        spool: Path,
        handle: Callable[[bytes, str], Awaitable[dict[str, Any]]],
        partition_of: Callable[[str], str] | None = None,
    ) -> "KafkaAdapter":
        kafka = import_module("confluent_kafka")

        common = {"bootstrap.servers": bootstrap, "log_level": 0}
        consumer = kafka.Consumer(
            common
            | {
                "group.id": group,
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                "max.poll.interval.ms": 600_000,
            }
        )
        producer = kafka.Producer(common | {"enable.idempotence": True, "message.timeout.ms": 4000})
        instance = cls(consumer, producer, topic, spool, handle, partition_of)
        consumer.subscribe([topic])
        instance.task = asyncio.create_task(instance.run())
        return instance

    def send(self, topic: str, partition: str, data: dict[str, object]) -> None:
        failures = []

        def delivered(error: Any, _: Any) -> None:
            if error is not None:
                failures.append(error)

        self.producer.produce(
            topic, key=partition.encode(), value=canonical(data).encode(), on_delivery=delivered
        )
        if self.producer.flush(5) or failures:
            raise ConnectionError("kafka_delivery_failed")

    def publish(self, call_fingerprint: str, replay_ref: str) -> None:
        if not PARTITION.fullmatch(call_fingerprint) or not REPLAY_REF.fullmatch(replay_ref):
            raise ValueError("invalid replay reference")
        blob, form = self.spool_input(replay_ref)
        self.check_partition(blob, form, call_fingerprint)
        self.send(
            self.topic,
            call_fingerprint,
            {"input": replay_ref, "checksum": sha256(blob).hexdigest()},
        )

    def read(self, message: Any) -> tuple[bytes, str]:
        raw, key = message.value(), message.key()
        if not isinstance(raw, bytes) or len(raw) > 1024 or not isinstance(key, bytes):
            raise ValueError("invalid kafka envelope")
        if not PARTITION.fullmatch(key.decode("ascii")):
            raise ValueError("invalid partition fingerprint")
        data = decode(raw.decode("utf-8"))
        if not isinstance(data, dict) or set(data) != {"input", "checksum"}:
            raise ValueError("invalid kafka input")
        ref = data["input"]
        if not isinstance(ref, str) or not REPLAY_REF.fullmatch(ref):
            raise ValueError("invalid replay ref")
        if not isinstance(data["checksum"], str) or not PARTITION.fullmatch(data["checksum"]):
            raise ValueError("invalid spool checksum")
        blob, form = self.spool_input(ref)
        self.check_partition(blob, form, key.decode("ascii"))
        if sha256(blob).hexdigest() != data["checksum"]:
            raise ValueError("spool source changed")
        return blob, form

    def check_partition(self, blob: bytes, form: str, fingerprint: str) -> None:
        batch = load_bytes(blob, "." + form)
        if len(batch.calls) != 1 or batch.dead_letters:
            raise ValueError("Kafka input requires exactly one valid call")
        if self.partition_of and self.partition_of(batch.calls[0].call.call_id) != fingerprint:
            raise ValueError("Kafka partition fingerprint mismatch")

    def spool_input(self, ref: str) -> tuple[bytes, str]:
        path = (self.spool / ref).resolve()
        if path.parent != self.spool:
            raise ValueError("invalid spool path")
        with path.open("rb") as handle:
            blob = handle.read(32 * 1024 * 1024 + 1)
        if len(blob) > 32 * 1024 * 1024:
            raise ValueError("spool size limit")
        return blob, path.suffix[1:]

    async def consume(self, message: Any) -> None:
        try:
            blob, form = await asyncio.to_thread(self.read, message)
        except ValueError:
            # Only permanent input errors may be acknowledged through the DLQ.
            await asyncio.to_thread(
                self.send,
                self.topic + ".dlq",
                "0" * 64,
                {
                    "code": "audit_failed",
                    "offset": int(message.offset()),
                    "partition": int(message.partition()),
                },
            )
        else:
            await self.audit_delivery(blob, form)
        offsets = await asyncio.to_thread(self.consumer.commit, message=message, asynchronous=False)
        if any(getattr(partition, "error", None) for partition in (offsets or ())):
            raise ConnectionError("kafka_commit_failed")

    async def audit_delivery(self, blob: bytes, form: str) -> None:
        for attempt in range(3):
            try:
                result = await self.handle(blob, form)
                if result.get("durable") is not True:
                    raise RuntimeError("durability_unavailable")
            except Exception:
                if attempt == 2:
                    raise RuntimeError("durability_unavailable") from None
                await asyncio.sleep(0.05 * 2**attempt)
            else:
                return

    async def run(self) -> None:
        while not self.stopping:
            try:
                message = await asyncio.to_thread(self.consumer.poll, 0.25)
                if message is not None and message.error():
                    raise ConnectionError
                self.ready = bool(self.consumer.assignment())
                if message is not None:
                    await self.consume(message)
            except Exception:
                self.ready = False
                return

    async def close(self) -> None:
        self.stopping = True
        if self.task:
            await self.task
        await asyncio.to_thread(self.consumer.close)
