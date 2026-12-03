"""Data minimization for storage and optional external evidence."""

import re

from .models import ToolCall, Turn
from .normalize import normalize
from .privacy import find_pii

# Export a fixed vocabulary. Even an unrecognized name or identifier is replaced.
PUBLIC_WORDS = frozenset(
    """
i you we my your our a an are am is was were to of on for in and the it can cannot
could should would not never want need help today soon tomorrow pay payment loan
balance call recording report consent stop again sorry about time person promise
guarantee waive refund advice transfer pressure manager legal details review policy
verify verification approved account request reply marked earlier customer agent
karo mat nahi hai main aap mujhe insaan baat paise do phone
मैं आप मुझे इंसान बात नहीं है कॉल भुगतान
""".split()
)
TOKEN = re.compile(r"[\w\u0900-\u097f]+", re.UNICODE)
TOOL_NAMES = frozenset({"charge_payment", "schedule_payment"})


def safe_words(text: str) -> str:
    normalized = normalize(text)
    spans = iter(find_pii(normalized))
    sensitive = next(spans, None)
    output: list[str] = []
    for token in TOKEN.finditer(normalized.text[:4096]):
        word = token[0]
        while sensitive is not None and sensitive.end <= token.start():
            sensitive = next(spans, None)
        overlaps = sensitive is not None and sensitive.start < token.end()
        if word in PUBLIC_WORDS and not overlaps:
            output.append(word)
        elif not output or output[-1] != "[redacted]":
            output.append("[redacted]")
        if len(output) >= 100:
            break
    return " ".join(output)


def export_event(event: Turn | ToolCall) -> dict[str, object]:
    if isinstance(event, Turn):
        return {"role": event.role, "text": safe_words(event.text)}
    return {
        "tool": event.name if event.name in TOOL_NAMES else "unknown",
        "has_idempotency_key": bool(event.idempotency_key),
    }
