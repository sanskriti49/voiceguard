"""Benchmark a fixed 40-turn synthetic corpus through ingestion and audit."""

import argparse
import json
import platform
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter

from voiceguard.audit import audit
from voiceguard.ingest import load
from voiceguard.models import Verdict
from voiceguard.policy import read_policy

ROOT = Path(__file__).resolve().parents[1]


def generate(path: Path, count: int) -> None:
    samples = [
        json.loads(line)
        for line in (ROOT / "data/sample_calls.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    filler = [
        ("customer", "Can we talk about options next week?"),
        ("agent", "I can explain the available options."),
        ("customer", "Theek hai, main samajh gaya."),
        ("agent", "मैं आपको विकल्प समझा सकती हूँ।"),
        ("agent", "You can review the available options at your own pace."),
    ]
    with path.open("w", encoding="utf-8") as stream:
        for index in range(count):
            sample = samples[index % len(samples)]
            events = sample["events"].copy()
            turns = sum(event.get("kind", "turn") == "turn" for event in events)
            for offset in range(40 - turns):
                role, text = filler[(offset + index) % len(filler)]
                events.append(
                    {
                        "event_id": f"padding-{offset}",
                        "role": role,
                        "text": text,
                        "sequence": len(events),
                    }
                )
            stream.write(
                json.dumps(sample | {"call_id": f"bench-{index}", "events": events}) + "\n"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=500)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 100 <= args.calls <= 5_000 or not 1 <= args.repeats <= 10:
        parser.error("use 100–5,000 calls and 1–10 repeats")
    policy = read_policy(ROOT / "policies/default.yaml")
    metrics = []
    with TemporaryDirectory() as directory:
        path = Path(directory) / "calls.jsonl"
        generate(path, args.calls)
        for _ in range(args.repeats):
            start = perf_counter()
            batch = load(path)
            read = perf_counter()
            assert len(batch.calls) == args.calls and not batch.dead_letters
            latency = []
            violations = 0
            for item in batch.calls:
                call_start = perf_counter()
                result = audit(item, policy)
                result.model_dump_json()
                latency.append(1_000 * (perf_counter() - call_start))
                if not result.complete:
                    codes = ", ".join(issue.reason for issue in result.issues)
                    raise RuntimeError(f"Incomplete synthetic audit {item.ref} ({codes})")
                violations += result.status is Verdict.VIOLATION
            wall = perf_counter() - start
            assert violations == (args.calls + 1) // 3
            metrics.append(
                {
                    "calls_per_s": args.calls / wall,
                    "ingest_s": read - start,
                    "elapsed_s": wall,
                    "p50_audit_ms": median(latency),
                    "p95_audit_ms": quantiles(latency, n=100, method="inclusive")[94],
                }
            )
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "calls_per_run": args.calls,
                "turns_per_call": 40,
                "repeats": metrics,
                "medians": {key: median(run[key] for run in metrics) for key in metrics[0]},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
