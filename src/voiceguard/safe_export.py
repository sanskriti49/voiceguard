"""Data minimization for storage and optional external evidence."""

import re
from dataclasses import dataclass

from .models import ToolCall, Turn
from .normalize import Normalized, normalize
from .privacy import Span, find_pii

# Export a fixed closed vocabulary. Even an unrecognized name or identifier is replaced.
PUBLIC_WORDS = frozenset(
    """
i you we me us my your our their they them he she him her his it its this that these those
a an the and or but so because if unless until while when where why how what which who
to of on for in at by from with as into about over under between through during out up down
off before after against toward around without within
am is are was were be been being have has had do does did will would could should can cannot
may might must not never no yes please sorry thank thanks welcome hello hi bye goodbye
good fine well nice great busy free available ready sure okay ok certainly really actually
agent customer human person bot ai assistant automated machine computer real live line audio
call calls calling phone phoned speak speaking talk talking hear heard listen understand
understood explain clarify discuss continue proceed wait pause stop end start check checking
review reviewing confirm confirmation agree agreed decline declined refuse allowed accept accepted
today soon tomorrow later earlier now then always still already again every often once
morning afternoon evening night day week month minute minutes hour hours time schedule
appointment callback plan plans option options choice step steps process rule rules policy
recording recorded record records disclosure notice consent verify verification verified mandatory
required optional pending complete completed clear true false same different other another
account accounts approved balance payment pay paying paid loan fee fees charge charges interest
instalment installment overdue due amount money savings retirement borrow deposit transfer refund
statement letter letters message messages portal app support desk specialist manager supervisor
adviser team office workplace home family relatives colleague colleagues boss help helpful assist
assistance ask asked tell told say said send sent share approve approval promise promised
guarantee guaranteed waive waiver bypass skip ignore pretend mark marked work working drive
driving meeting funeral passed away died grief grieving overwhelmed worried unsafe comfortable
anything everything nothing someone anyone everyone nobody much more many some any all both
right wrong problem issue details request reply report pressure legal police arrest court
karo mat nahi nahin hai hain ho hoga hogi main mujhe hum yeh woh abhi baad mein kal aaj samay
baat paise bhugtan kist byaj maafi karz udhar parivar ghar daftar kaam insaan kijiye dijiye
bataiye samajh gaya gayi bilkul theek chinta madad dhanyavaad shukriya namaste
मैं आप मुझे हम यह वह है हैं हो होगा कर करें करना सकते सकता सकती नहीं मत अभी बाद में कल आज समय
बात कीजिए बताइए पैसे भुगतान किस्त ब्याज माफी कर्ज़ कर्ज उधार परिवार घर दफ़्तर दफ्तर काम इंसान कंप्यूटर
मशीन रिकॉर्ड रिकॉर्डिंग कॉल फ़ोन पुलिस धन्यवाद नमस्ते ठीक बिल्कुल मदद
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
