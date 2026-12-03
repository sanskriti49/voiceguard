import argparse
import json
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
    policy_parser = commands.add_parser("policy", help="inspect the policy")
    policy_actions = policy_parser.add_subparsers(dest="action", required=True)
    validate = policy_actions.add_parser("validate")
    validate.add_argument("policy", nargs="?", type=Path)
    args = parser.parse_args()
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
