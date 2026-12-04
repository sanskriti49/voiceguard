"""Run the paced synthetic load and verify known critical targets in its durable ledger."""

import argparse
import asyncio
import hmac
import json
from collections import Counter
from contextlib import closing
from pathlib import Path
from sqlite3 import connect

from voiceguard import phase4_perf
from voiceguard.ingest import canonical
from voiceguard.learning import Model


def verify_ledger(database: Path, workload_calls: list[dict]) -> dict:
    with closing(connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        key = connection.execute("SELECT value FROM settings WHERE key='identity'").fetchone()[0]
        persisted = {}
        for call_key, result in connection.execute("SELECT call_key,result FROM jobs"):
            output = json.loads(result)
            persisted[call_key] = (
                output["status"],
                {
                    (finding["rule_id"], finding["evidence"]["event_ref"])
                    for finding in output["findings"]
                    if finding["confirmed"]
                },
            )
        expected = Counter()
        found = Counter()
        for raw in workload_calls:
            identity = canonical(["call", raw["call_id"]]).encode()
            call_key = hmac.digest(key, identity, "sha256").hex()
            status, findings = persisted[call_key]
            for position, event in enumerate(raw["events"], 1):
                if event.get("name") == "charge_payment":
                    rule = "CHARGE_CONSENT"
                elif event.get("text", "").startswith("Your OTP is"):
                    rule = "PII_DISCLOSURE"
                else:
                    continue
                expected[rule] += 1
                found[rule] += status == "CRITICAL" and (rule, f"event-{position}") in findings
        if len(persisted) != len(workload_calls) or found != expected:
            raise RuntimeError(f"benchmark invariant failed: expected {expected}, found {found}")
    return {"expected": dict(expected), "confirmed_critical": dict(found)}


async def main(model_path: Path, seconds: int, trials: int, scenarios: set[str]) -> dict:
    measure = phase4_perf.measure

    async def verified_measure(database, blob, *args, **kwargs):
        row = await measure(database, blob, *args, **kwargs)
        ledger = row["ledger"]
        if not (
            row["event_accounting_exact"]
            and ledger["received"] == ledger["audited"] + ledger["rejected"]
            and ledger["audited"] == row["calls"]
            and ledger["rejected"] == 2
            and all(ledger[state] == 0 for state in ("dead_lettered", "pending", "duplicate"))
        ):
            raise RuntimeError("benchmark ledger did not reconcile")
        records = [json.loads(line) for line in blob.splitlines()[: row["calls"]]]
        row["checked_critical_targets"] = verify_ledger(database, records)
        row["checkpointed_database_bytes"] = database.stat().st_size
        return row

    # Measure the original pipeline first. Ledger verification runs outside its timing.
    phase4_perf.measure = verified_measure
    try:
        return await phase4_perf.experiment(
            Model.load(model_path),
            "candidate",
            seconds=seconds,
            trials=trials,
            include=scenarios,
            warm=True,
            malformed=True,
        )
    finally:
        phase4_perf.measure = measure


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=60, choices=range(10, 121))
    parser.add_argument("--trials", type=int, default=2, choices=(1, 2, 3))
    parser.add_argument(
        "--scenario", choices=[row[0] for row in phase4_perf.LOADS], action="append"
    )
    args = parser.parse_args()
    include = set(args.scenario or ("average", "peak_process", "burst_process"))
    report = asyncio.run(main(args.model, args.seconds, args.trials, include))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
