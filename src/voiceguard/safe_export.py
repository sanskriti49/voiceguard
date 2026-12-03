"""Data minimization for storage and optional external evidence."""

import re
from dataclasses import dataclass

from .models import ToolCall, Turn
from .normalize import Normalized, normalize
from .privacy import Span, find_pii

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


@dataclass(frozen=True, slots=True)
class Projection:
    text: str
    # Each row tracks one display token, including merged masks.
    mapping: list[tuple[int, int, int, int]]

    def locate(self, a: int, b: int) -> tuple[int, int] | None:
        overlaps = [(x, y) for start, end, x, y in self.mapping if start < b and end > a]
        return (overlaps[0][0], overlaps[-1][1]) if overlaps else None


def project(text: str) -> Projection:
    normalized = normalize(text)
    return project_normalized(normalized, find_pii(normalized))


def project_normalized(normalized: Normalized, pii: list[Span]) -> Projection:
    spans = iter(sorted(pii, key=lambda span: (span.start, span.end)))
    sensitive = next(spans, None)
    output: list[str] = []
    mapping: list[tuple[int, int, int, int]] = []
    cursor = 0
    for token in TOKEN.finditer(normalized.text[:4096]):
        word = token[0]
        start, end = normalized.original_span(*token.span())
        while sensitive is not None and sensitive.end <= token.start():
            sensitive = next(spans, None)
        overlaps = sensitive is not None and sensitive.start < token.end()
        value = word if word in PUBLIC_WORDS and not overlaps else "[redacted]"
        if value == "[redacted]" and output and output[-1] == value:
            a, _, x, y = mapping[-1]
            mapping[-1] = a, end, x, y
            continue
        cursor += bool(output)
        output.append(value)
        mapping.append((start, end, cursor, cursor + len(value)))
        cursor += len(value)
        if len(output) >= 100:
            break
    return Projection(" ".join(output), mapping)


def safe_words(text: str) -> str:
    return project(text).text


def export_event(event: Turn | ToolCall, projection: Projection | None = None) -> dict[str, object]:
    timestamp = event.timestamp.isoformat() if event.timestamp else None
    if isinstance(event, Turn):
        return {
            "role": event.role,
            "text": (projection or project(event.text)).text,
            "timestamp": timestamp,
            "audio": event.audio.model_dump(mode="json") if event.audio else None,
        }
    return {
        "tool": event.name if event.name in TOOL_NAMES else "unknown",
        "has_idempotency_key": bool(event.idempotency_key),
        "timestamp": timestamp,
    }
