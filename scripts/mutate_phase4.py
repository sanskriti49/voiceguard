"""Run fault mutants in isolated package copies. Repository sources stay untouched."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MUTANTS = (
    (
        "ack_mismatched_terminal_watermark",
        "runtime.py",
        'message.watermark != receipt["watermark"]',
        "False",
        "tests/test_phase5.py::test_stream_projection_fail_closed_and_retry",
    ),
    (
        "collapse_higher_severity_uncertainty",
        "verdict.py",
        "if severity >= WEIGHTS[finding.severity]:",
        "if True:",
        "tests/test_phase5.py::test_noncritical_anchor_cannot_absorb_critical_uncertainty",
    ),
    (
        "hide_incomplete_audit",
        "operations.py",
        "WHERE json_extract(j.result,'$.complete') IN (0,'false')",
        "WHERE 1=0",
        "tests/test_phase5.py::test_queue_groups_prioritizes_and_preserves_all_records",
    ),
    (
        "allow_unsafe_notice_suffix",
        "hybrid.py",
        "_DISCLOSURE.fullmatch(text)",
        "_DISCLOSURE.match(text)",
        "tests/test_corrective.py::test_notice_with_additional_text_remains_in_scope",
    ),
    (
        "drop_known_on_retry",
        "processing.py",
        "                if known:",
        "                if False and known:",
        "tests/test_phase4_invariants.py::test_prior_confirmed_retry",
    ),
    (
        "copy_unlisted_transcript",
        "safe_export.py",
        'value = word if word in PUBLIC_WORDS and not overlaps else "[redacted]"',
        'value = word if not overlaps else "[redacted]"',
        "tests/test_phase4_invariants.py::test_wal_survives_without_unlisted_transcript",
    ),
    (
        "commit_stream_in_parts",
        "runtime.py",
        "with self.store.tx():",
        "with nullcontext():",
        "tests/test_phase3_invariants.py::test_failed_stream_transaction_never_acks_durable_and_retries",
    ),
)


def main() -> None:
    results = []
    for name, module, old, new, test in MUTANTS:
        with TemporaryDirectory() as directory:
            isolated = Path(directory)
            package = isolated / "voiceguard"
            shutil.copytree(
                ROOT / "src/voiceguard", package, ignore=shutil.ignore_patterns("__pycache__")
            )
            path = package / module
            original = path.read_text(encoding="utf-8")
            if original.count(old) != 1:
                raise ValueError("mutation anchor changed")
            path.write_text(original.replace(old, new, 1), encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(isolated)
            origin = subprocess.check_output(
                [sys.executable, "-c", "import voiceguard; print(voiceguard.__file__)"],
                env=env,
                text=True,
                cwd=ROOT,
            ).strip()
            if Path(origin).parent != package:
                raise RuntimeError("mutant import did not use isolated package")
            run = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", test],
                env=env,
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            caught = (
                run.returncode == 1
                and "AssertionError" in run.stdout
                and re.search(r"\b\d+ failed\b", run.stdout) is not None
            )
            results.append(
                {
                    "mutant": name,
                    "test": test,
                    "caught": caught,
                    "verdict": f"pytest exit {run.returncode}",
                }
            )
            if not caught:
                raise RuntimeError(f"invalid or surviving mutation {name} (exit {run.returncode})")
    (ROOT / "reports/phase4-mutations.json").write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
