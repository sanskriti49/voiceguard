import re
from collections import deque
from dataclasses import dataclass

from .normalize import Normalized, normalize

D = (
    "0123456789",
    "1234067895",
    "2340178956",
    "3401289567",
    "4012395678",
    "5987604321",
    "6598710432",
    "7659821043",
    "8765932104",
    "9876543210",
)
P = (
    "0123456789",
    "1576283094",
    "5803796142",
    "8916043527",
    "9453126870",
    "4286573901",
    "2793806415",
    "7046913258",
)
NUMERIC = re.compile(r"(?<![a-z0-9])\d{3,19}(?![a-z0-9])")
PAN = re.compile(r"\b[a-z]{3}[abcfghljpt][a-z]\d{4}[a-z]\b")
IFSC = re.compile(r"\b[a-z]{4}0[a-z0-9]{6}\b")
ADDRESS = re.compile(r"(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*")
EMAIL_TLD = re.compile(r"\.[a-z]{2,24}$")
UPI = re.compile(r"(?:upi|vpa|भुगतान|payment)\W{0,12}$")
UPI_HANDLE = re.compile(r"^(?:ok[a-z]+|ybl|ibl|axl|paytm|apl|upi|sbi|icici|hdfcbank|oksbi)$")
CUE = re.compile(
    r"(?<!\w)(?:otp|cvv|pin|password|passwd|aadhaar|aadhar|आधार|card(?: number)?|"
    r"(?:bank )?(?:account|a/c)(?: number| no\.?)?|खाता(?: नंबर)?|phone(?: number)?|मोबाइल)"
    r"(?:\s+(?:is|hai|है|number|no\.?|ending|with|code|होगा))*\s*[:=#-]?\s*$"
)
PASSWORD = re.compile(r"\b(?:password|passwd)(?:\s+(?:is|hai)|\s*[:=])\s*([^\s,;]+)")
TAIL = re.compile(r"(?<!\w)\d{1,18}(?:[\s.,;!?-]*)$")
HEAD = re.compile(r"^\s*(?:and\s+|aur\s+|और\s+)?(\d{1,18})(?!\w)")
TOKEN_TAIL = re.compile(r"(?<![\w@.+-])[a-z0-9][a-z0-9@._+-]{1,63}\s*$")
TOKEN_HEAD = re.compile(r"^\s*([a-z0-9@._+-]{1,64})(?![\w@.+-])")
IDENTIFIER_CUE = re.compile(r"(?:pan|ifsc|email|upi|vpa)\s*(?:is|hai|:|=)?\s*$")


@dataclass(frozen=True, slots=True)
class Span:
    kind: str
    start: int
    end: int


def luhn(value: str) -> bool:
    if not 13 <= len(value) <= 19 or not value.isascii() or not value.isdigit():
        return False
    if len(set(value)) == 1:
        return False
    return (
        sum(
            digit if i % 2 == 0 else digit * 2 - (9 if digit > 4 else 0)
            for i, digit in enumerate(map(int, reversed(value)))
        )
        % 10
        == 0
    )


def verhoeff(value: str) -> bool:
    if not re.fullmatch(r"[2-9][0-9]{11}", value):
        return False
    state = 0
    for i, digit in enumerate(map(int, reversed(value))):
        state = int(D[state][int(P[i % 8][digit])])
    return state == 0


def numeric_kind(value: str, prefix: str) -> str | None:
    cue = CUE.search(prefix[-64:])
    if cue:
        label = cue[0].strip()
        for name, minimum, maximum, kind in (
            ("otp", 4, 8, "otp"),
            ("cvv", 3, 4, "cvv"),
            ("pin", 4, 8, "pin"),
            ("password", 3, 19, "password"),
            ("passwd", 3, 19, "password"),
            ("aadhaar", 12, 12, "aadhaar"),
            ("aadhar", 12, 12, "aadhaar"),
            ("आधार", 12, 12, "aadhaar"),
            ("card", 13, 19, "card"),
            ("phone", 10, 12, "phone"),
            ("मोबाइल", 10, 12, "phone"),
            ("", 8, 18, "account"),
        ):
            if label.startswith(name):
                if minimum <= len(value) <= maximum:
                    return kind
                break
    if luhn(value):
        return "card"
    if verhoeff(value):
        return "aadhaar"
    if re.fullmatch(r"(?:91)?[6-9]\d{9}", value):
        return "phone"
    return None


def find_pii(norm: Normalized) -> list[Span]:
    text = norm.text
    matches = [
        Span(kind, *match.span())
        for kind, pattern in (("pan", PAN), ("ifsc", IFSC))
        for match in pattern.finditer(text)
    ]
    for match in ADDRESS.finditer(text):
        label = None
        if UPI_HANDLE.fullmatch(match[0].split("@")[1]) or UPI.search(
            text[max(0, match.start() - 30) : match.start()]
        ):
            label = "upi"
        elif EMAIL_TLD.search(match[0]):
            label = "email"
        if label:
            matches.append(Span(label, *match.span()))
    for match in NUMERIC.finditer(text):
        kind = numeric_kind(match[0], text[max(0, match.start() - 64) : match.start()])
        if kind:
            matches.append(Span(kind, *match.span()))
    matches.extend(
        Span("password", *match.span(1))
        for match in PASSWORD.finditer(text)
        if match[1] not in {"never", "private", "secret", "required", "optional"}
    )
    return sorted(matches, key=lambda span: (span.start, span.end, span.kind))


@dataclass(frozen=True, slots=True)
class Fragment:
    event: int
    ordinal: int
    prefix: str
    value: str
    start: int
    end: int


def split_pii(turns: list[tuple[int, str, Normalized]]) -> dict[int, list[Span]]:
    found: dict[int, list[Span]] = {}
    pending: dict[str, deque[Fragment]] = {}
    prior_text: dict[str, tuple[int, int, str]] = {}
    for ordinal, (index, role, norm) in enumerate(turns):
        history = pending.setdefault(role, deque(maxlen=3))
        head = HEAD.search(norm.text)
        while history and ordinal - history[0].ordinal > 4:
            history.popleft()
        if head and history:
            parts = list(history)
            for offset in range(len(parts)):
                subset = parts[offset:]
                digits = "".join(part.value for part in subset) + head[1]
                prefix = subset[0].prefix
                kind = numeric_kind(digits, prefix)
                # A contextual fragment can also qualify on its own (e.g. a four-digit OTP).
                if kind and not all(numeric_kind(part.value, prefix) == kind for part in subset):
                    for fragment in subset:
                        found.setdefault(fragment.event, []).append(
                            Span(kind, fragment.start, fragment.end)
                        )
                    found.setdefault(index, []).append(Span(kind, *head.span(1)))
                elif kind and CUE.search(prefix):
                    found.setdefault(index, []).append(Span(kind, *head.span(1)))
        tail = TAIL.search(norm.text)
        if not tail or (history and (not head or head.span(1)[0] != tail.start())):
            history.clear()
        if tail:
            tail_digits = re.match(r"\d+", tail[0])
            assert tail_digits is not None
            history.append(
                Fragment(
                    index,
                    ordinal,
                    norm.text[max(0, tail.start() - 64) : tail.start()],
                    tail_digits[0],
                    tail.start(),
                    tail.start() + len(tail_digits[0]),
                )
            )
        previous = prior_text.get(role)
        if previous and ordinal - previous[0] <= 4:
            _, last_index, last_text = previous
            left = TOKEN_TAIL.search(last_text)
            right = TOKEN_HEAD.search(norm.text)
            if left and right:
                first = left[0].rstrip()
                prefix = last_text[max(0, left.start() - 32) : left.start()]
                if "@" in first + right[1] or IDENTIFIER_CUE.search(prefix):
                    joined = first + right[1]
                    for span in find_pii(normalize(prefix + joined)):
                        if (
                            span.kind in {"pan", "ifsc", "email", "upi"}
                            and span.start == len(prefix)
                            and span.end == len(prefix + joined)
                        ):
                            found.setdefault(last_index, []).append(
                                Span(span.kind, left.start(), left.start() + len(first))
                            )
                            found.setdefault(index, []).append(Span(span.kind, *right.span(1)))
        prior_text[role] = (ordinal, index, norm.text)
    return found


def redact_mapped(
    original: str, norm: Normalized | None = None, extra: tuple[Span, ...] = ()
) -> tuple[str, list[tuple[int, int]]]:
    """Scrub sensitive spans from original text and return sorted merged source intervals."""
    norm = norm if norm is not None else normalize(original)
    spans = sorted(norm.original_span(span.start, span.end) for span in (*find_pii(norm), *extra))
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    for start, end in reversed(merged):
        original = original[:start] + "[REDACTED]" + original[end:]
    return original, merged


def redact(original: str, norm: Normalized | None = None, extra: tuple[Span, ...] = ()) -> str:
    redacted, _ = redact_mapped(original, norm, extra)
    return redacted
