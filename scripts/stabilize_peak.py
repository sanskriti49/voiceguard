"""Matched 463 turns/s benchmark on synthetic data, with loop and SQLite timing."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from voiceguard import phase4_perf
from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.learning import Model
from voiceguard.processing import Settings, latency_summary
from voiceguard.store import Store


async def run(model_path, seconds):
    attempts = []
    commits = []
    lag = []

    class BenchStore(Store):
        def _identity(self):
            super()._identity()
            # Match worker partition assignment in disposable synthetic ledgers only.
            self.key = bytes(32)

        def attempt(self, job, maximum):
            tick = perf_counter()
            result = super().attempt(job, maximum)
            attempts.append((perf_counter() - tick) * 1000)
            return result

        def finish(self, batch):
            tick = perf_counter()
            super().finish(batch)
            commits.append((perf_counter() - tick) * 1000)

    async def heartbeat():
        while True:
            start = perf_counter()
            await asyncio.sleep(0.01)
            lag.append(max(0, perf_counter() - start - 0.01) * 1000)

    cpu = CpuAudit(select_policy(None), Model.load(model_path), trace_monitors=True)
    cpu.model.cache_size = 0
    blob = phase4_perf.workload(max(120, int(900 * seconds / 26)))
    orig = phase4_perf.Store
    phase4_perf.Store = BenchStore
    try:
        with TemporaryDirectory() as tmp:
            tick = asyncio.create_task(heartbeat())
            try:
                record = await phase4_perf.measure(
                    Path(tmp) / "trial.db",
                    blob,
                    cpu,
                    Settings(workers=4, mode="process"),
                    463.0,
                    seconds,
                    prestart=True,
                )
            finally:
                tick.cancel()
                await asyncio.gather(tick, return_exceptions=True)
        timing = {"loop_lag_ms": lag, "sqlite_attempt_ms": attempts, "sqlite_commit_ms": commits}
        record.update(
            {key: latency_summary(v) | {"max": max(v, default=0)} for key, v in timing.items()}
        )
        return {
            "environment": phase4_perf.environment(),
            "model": cpu.model.version,
            "policy": cpu.policy.sha256,
            "trials": {"peak_process": [record]},
            "semantics": "Matched synthetic partition key, warm four process lanes, offer-to-SQLite commit.",
        }
    finally:
        phase4_perf.Store = orig


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=90)
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(run(args.model, args.seconds)), indent=2) + "\n")
