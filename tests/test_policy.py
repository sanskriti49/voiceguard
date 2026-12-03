import copy

import pytest

from voiceguard.policy import PolicyError, compile_policy, read_policy


def document():
    return {
        "version": "v1",
        "rules": [
            {
                "id": "NEW_POLICY",
                "detector": "phrase",
                "scope": "turn",
                "severity": "low",
                "remediation": "Choose a different greeting.",
                "params": {"patterns": ["greeting"]},
            }
        ],
    }


def test_canonical_hash_ignores_rule_order_and_explicit_defaults():
    base = document()
    base["rules"].append(base["rules"][0] | {"id": "SECOND"})
    other = copy.deepcopy(base)
    other["rules"].reverse()
    other["rules"][0]["enabled"] = True
    other["rules"][0]["params"]["exclude"] = []
    assert compile_policy(base).sha256 == compile_policy(other).sha256
    other["rules"][0]["enabled"] = False
    assert compile_policy(base).sha256 != compile_policy(other).sha256
    assert len(compile_policy(other).rules) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"detector": "bad"},
        {"scope": "tool"},
        {"params": {"patterns": ["("]}},
        {"params": {"patterns": ["a*"]}},
        {"params": {"patterns": ["valid"], "wrong": True}},
        {"params": {"patterns": [45]}},
        {
            "detector": "monitor",
            "scope": "temporal",
            "params": {"kind": "at_most_n", "trigger": "magic", "limit": 2},
        },
        {
            "detector": "monitor",
            "scope": "temporal",
            "params": {
                "kind": "within",
                "trigger": "start",
                "target": "start",
                "limit": 2,
                "unit": "turns",
            },
        },
        {
            "detector": "monitor",
            "scope": "temporal",
            "params": {
                "kind": "within",
                "trigger": "start",
                "target": "handoff",
                "limit": "2",
                "unit": "turns",
            },
        },
        {
            "detector": "hours",
            "scope": "call",
            "params": {"start_hour": 6, "end_hour": 22, "default_timezone": "Fake/Zone"},
        },
        {"detector": "hours", "scope": "call", "params": {"start_hour": 20, "end_hour": 8}},
        {"detector": "claim_mismatch", "params": {"field": "balance_paise", "pattern": "(123)"}},
        {"detector": "pii", "params": {"kinds": ["nickname"]}},
        {"detector": "tool_arguments", "scope": "tool", "params": {"ceilings_paise": {"fee": 0}}},
    ],
)
def test_invalid_params_rejected(change):
    base = document()
    base["rules"][0].update(change)
    with pytest.raises(PolicyError):
        compile_policy(base)


def test_duplicate_rules_and_yaml_keys(tmp_path):
    base = document()
    base["rules"].append(base["rules"][0])
    with pytest.raises(PolicyError, match="duplicate rule id"):
        compile_policy(base)
    path = tmp_path / "bad.yaml"
    for raw in ["version: v1\nversion: v2\n", "version: &a [*a]\n"]:
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(PolicyError):
            read_policy(path)
