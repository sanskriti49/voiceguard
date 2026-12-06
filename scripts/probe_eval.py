"""Audit labelled probe calls with Tier 0 + Tier 1 and print each verdict and its findings.

Usage: python scripts/probe_eval.py MODEL.json data/threat_probes.jsonl [more.jsonl ...]
"""

import json
import sys
from pathlib import Path

from voiceguard.cli import select_policy
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import load
from voiceguard.learning import Model

model = Model.load(Path(sys.argv[1]))
cpu = CpuAudit(select_policy(None), model)
out = {}
for path in sys.argv[2:]:
    batch = load(Path(path))
    names = [json.loads(line)["call_id"] for line in open(path, encoding="utf-8")]
    res = {}
    for name, item in zip(names, batch.calls, strict=True):
        r = cpu(item).result()
        res[name] = [
            r.status.value,
            sorted({f"{s.rule_id}:{s.evidence.reason}" for s in r.findings}),
        ]
    out[Path(path).name] = res
print(json.dumps(out, indent=1, ensure_ascii=False))
