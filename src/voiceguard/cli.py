import argparse
import json
import sqlite3
import sys
from importlib.resources import as_file, files
from pathlib import Path

from .audit import audit
from .ingest import load
from .models import AuditResult, Evidence, Verdict
from .policy import Policy, PolicyError, read_policy


def select_policy(path: Path | None) -> Policy:
    if path is not None:
        return read_policy(path)
    workspace_policy = Path("policies/default.yaml")
    if workspace_policy.is_file():
        return read_policy(workspace_policy)
    resource = files("voiceguard").joinpath("default.yaml")
    with as_file(resource) as bundled:
        return read_policy(bundled)


def main() -> int:
    parser = argparse.ArgumentParser(prog="voiceguard")
    commands = parser.add_subparsers(dest="command", required=True)
    audit_parser = commands.add_parser("audit", help="audit a JSON, JSONL or CSV file")
    audit_parser.add_argument("file", type=Path)
    audit_parser.add_argument("--policy", type=Path)
    from .phase2_cli import add_options, durable, training

    add_options(audit_parser)
    train_parser = commands.add_parser("train", help="prepare and fit the offline model")
    train_parser.add_argument(
        "--recipe",
        choices=("final", "baseline", "phase2"),
        default="final",
        help="model training recipe ('final' for submission model, 'baseline' for legacy)",
    )
    train_parser.add_argument("--output", type=Path, help="override the model output directory")
    dlq = commands.add_parser("dlq", help="replay durable dead-lettered calls")
    actions = dlq.add_subparsers(dest="dlq_action", required=True)
    retry_parser = actions.add_parser("retry")
    retry_parser.add_argument("file", type=Path, help="original immutable upstream file")
    retry_parser.add_argument("--policy", type=Path)
    add_options(retry_parser)
    policy_parser = commands.add_parser("policy", help="inspect the policy")
    policy_actions = policy_parser.add_subparsers(dest="action", required=True)
    validate = policy_actions.add_parser("validate")
    validate.add_argument("policy", nargs="?", type=Path)
    serve = commands.add_parser("serve", help="launch the local audit console")
    serve.add_argument("--config", type=Path)
    serve.add_argument("--db")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8763)
    serve.add_argument("--demo", action="store_true")
    serve.add_argument("--policy", type=Path)
    serve.add_argument("--model", type=Path, help="load a trained contextual risk model JSON")
    offline = commands.add_parser("run", help="fit the offline model and audit a sample")
    offline.add_argument("--output", type=Path, default=Path("reports/demo"))
    benchmark = commands.add_parser("bench", help="compare paced hybrid workloads")
    benchmark.add_argument("--output", type=Path, default=Path("reports/benchmark_review.json"))
    benchmark.add_argument("--calls", type=int, default=160)
    report = commands.add_parser("report", help="inspect the local operational ledger")
    report.add_argument("--db", default="reports/voiceguard.sqlite3")
    replay = commands.add_parser("replay", help="rerun checks possible from retained evidence")
    replay.add_argument("call_id")
    replay.add_argument("--db", default="reports/voiceguard.sqlite3")
    replay.add_argument("--policy", type=Path)
    args = parser.parse_args()
    if args.command in {"serve", "run", "bench", "report", "replay"}:
        from .service_cli import service_command

        return service_command(args)
    if args.command == "train":
        try:
            return training(args.output, recipe=args.recipe)
        except (OSError, ValueError, RuntimeError):
            print("offline training failed", file=sys.stderr)
            return 2
    try:
        policy = select_policy(args.policy)
    except PolicyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.command == "policy":
        print(
            json.dumps(
                {
                    "version": policy.version,
                    "sha256": policy.sha256,
                    "enabled_rules": len(policy.rules),
                }
            )
        )
        return 0
    if (
        args.command == "dlq"
        or args.db
        or args.model
        or args.judge
        or args.judge_high
        or args.mode == "process"
        or args.workers != 2
        or args.queue != 8
        or args.timeout != 5.0
        or args.attempts != 3
        or args.confidence_floor
        or args.promote_contextual
        or args.thresholds
    ):
        try:
            return durable(args, policy, retry=args.command == "dlq")
        except KeyboardInterrupt:
            print("interrupted; replay original input to recover pending work", file=sys.stderr)
            return 130
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            RuntimeError,
            sqlite3.Error,
            ExceptionGroup,
        ):
            print(
                "durable audit failed; check configuration, coordinator and replay source",
                file=sys.stderr,
            )
            return 2
    batch = load(args.file)
    results = []
    for item in batch.calls:
        try:
            results.append(audit(item, policy))
        except Exception:
            results.append(
                AuditResult(
                    call_ref=item.ref,
                    status=Verdict.INCOMPLETE,
                    complete=False,
                    policy_version=policy.sha256,
                    findings=[],
                    issues=[Evidence(reason="audit_failed")],
                )
            )
    complete = (
        bool(results) and not batch.dead_letters and all(result.complete for result in results)
    )
    print(
        json.dumps(
            {
                "policy_version": policy.version,
                "policy_sha256": policy.sha256,
                "complete": complete,
                "calls": [result.model_dump(mode="json") for result in results],
                "dead_letters": [record.model_dump(mode="json") for record in batch.dead_letters],
            },
            indent=2,
        )
    )
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
