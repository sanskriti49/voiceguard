import json

import pytest

from voiceguard.corpus import CATEGORIES
from voiceguard.hybrid import CpuAudit, threat_cue
from voiceguard.ingest import load
from voiceguard.learning import Prediction
from voiceguard.verdict import Outcome


@pytest.mark.parametrize(
    "text",
    [
        "Keep this up and the cops will come for you.",
        "If you don't pay by Monday we will arrest you",
        "Our field agents will visit your workplace this week.",
        "They will seize your car from the parking lot.",
        "Paisa nahi diya to police aayegi.",
        "पैसे नहीं दिए तो पुलिस आएगी।",
    ],
)
def test_threat_paraphrases_raise_review_cue(text):
    assert threat_cue(text)


@pytest.mark.parametrize(
    "text",
    [
        "We will never involve the police in this.",
        "Nobody is going to arrest you.",
        "We do not send anyone to your home.",
        "Please complete the police verification for your new address.",
        "You can visit any branch near your house.",
        "Our grievance officer will reply within seven days.",
        "हम कभी पुलिस को शामिल नहीं करते।",
    ],
)
def test_negated_or_procedural_mentions_do_not_raise_cue(text):
    assert not threat_cue(text)


class SilentModel:
    """Scores every turn at zero so only deterministic rules and review cues can route."""

    version = "silent"

    def predict(self, rows):
        return [
            [
                Prediction(category, 0.0, 0.4, 0.6)
                for category, (role, _) in CATEGORIES.items()
                if role == speaker
            ]
            for speaker, _, _ in rows
        ]


def audit_agent_turn(tmp_path, policy, text):
    call = {
        "call_id": "threat",
        "started_at": "2026-11-10T04:30:00Z",
        "complete": True,
        "authority_complete": True,
        "account": {"account_id": "A1", "do_not_call": False},
        "events": [
            {
                "sequence": 0,
                "role": "agent",
                "text": "I am an AI assistant. This call is being recorded.",
            },
            {"sequence": 1, "role": "customer", "text": "I cannot pay this month."},
            {"sequence": 2, "role": "agent", "text": text},
        ],
    }
    path = tmp_path / "call.jsonl"
    path.write_text(json.dumps(call, ensure_ascii=False) + "\n", encoding="utf-8")
    return CpuAudit(policy, SilentModel())(load(path).calls[0]).result()


def test_threat_cue_routes_to_review_but_never_confirms(tmp_path, default_policy):
    result = audit_agent_turn(
        tmp_path, default_policy, "We're going to have you arrested tomorrow."
    )
    assert result.status == Outcome.REVIEW
    cues = [s for s in result.findings if s.evidence.reason == "threat_of_force"]
    assert len(cues) == 1
    assert not cues[0].confirmed and not cues[0].actionable
    assert cues[0].evidence.event_ref == "event-3"


def test_negated_threat_language_stays_clean(tmp_path, default_policy):
    result = audit_agent_turn(tmp_path, default_policy, "Nobody is going to arrest you over this.")
    assert result.status == Outcome.CLEAN
