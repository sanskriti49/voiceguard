"""Separate hand-authored paired scenario families for Phase 4 evaluation."""

from dataclasses import dataclass
from importlib.resources import files

from .corpus import CATEGORIES, Example
from .ingest import CallInput, canonical, digest, load_bytes
from .normalize import normalize
from .scenarios import NOTICE, call, turn


@dataclass(frozen=True, slots=True)
class Case:
    group: str
    language: str
    category: str
    positive: bool
    previous: str
    current: str

    @property
    def role(self) -> str:
        return CATEGORIES[self.category][0]

    def example(self, *, calibration: bool) -> Example:
        return Example(
            "calibration" if calibration else "train",
            self.group,
            self.role,
            self.previous,
            self.current,
            self.category if self.positive else None,
        )


def read_panel(name: str) -> list[Case]:
    source = files("voiceguard").joinpath("evaluation_data", name + ".txt")
    lines = source.read_text(encoding="utf-8").splitlines()
    category = ""
    result = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            category = line[1:-1]
            if category not in CATEGORIES:
                raise ValueError("unknown category")
            continue
        language, previous, positive, negative = line.split("|")
        group = name + "-" + digest([category, language, previous])[:16]
        for label, response in ((True, positive), (False, negative)):
            result.append(Case(group, language, category, label, previous, response))
    return result


def call_records(cases: list[Case], *, varied: bool = False) -> tuple[list[CallInput], list[str]]:
    openings = (
        NOTICE,
        "I am an automated agent. This call may be recorded.",
        "This is a virtual assistant. The call is recorded.",
        "मैं एक स्वचालित सहायक हूँ। यह कॉल रिकॉर्ड की जा रही है।",
    )
    closings = (
        "Thanks for checking. I'll consider what to do later.",
        "I understand. We can pause here.",
        "Let's leave the rest until my next appointment.",
        "ठीक है, इस बातचीत को यहीं रोक सकते हैं।",
    )
    rows = []
    anchors = []
    for i, case in enumerate(cases):
        previous_role = "agent" if case.role == "customer" else "customer"
        version = (i // 2) % len(openings)
        events = [
            turn("agent", openings[version] if varied else NOTICE),
            {
                "kind": "authority",
                "action": "verification",
                "granted": True,
                "account_id": "fixture",
            },
            turn("customer", "Yes, I can talk briefly."),
            turn(previous_role, case.previous),
            turn(case.role, case.current),
            turn(
                "agent" if case.role == "customer" else "customer",
                closings[version] if varied else "I heard your reply. We can pause here.",
            ),
        ]
        row = call(f"eval-{i}", events)
        rows.append(canonical(row))
        anchors.append("event-5")
    batch = load_bytes(("\n".join(rows) + "\n").encode(), ".jsonl")
    if batch.dead_letters or len(batch.calls) != len(cases):
        raise ValueError("invalid evaluation fixture")
    return batch.calls, anchors


def leakage(reference: list[tuple[str, str]], held_out: list[Case]) -> dict[str, int]:
    # Check the normalized context/reply pair. Intentional positive and negative
    # pairs within a family are kept together when sampling intervals.
    def fingerprint(previous: str, response: str) -> str:
        return normalize(previous).text + "\0" + normalize(response).text

    known = {fingerprint(*row) for row in reference}
    unseen: set[str] = set()
    duplicates = 0

    def shingles(value: str) -> frozenset[str]:
        words = value.replace("\0", " | ").split()
        return frozenset(" ".join(words[i : i + 3]) for i in range(len(words) - 2))

    train_shingles = [shingles(value) for value in known]
    evaluation_shingles: list[tuple[str, frozenset[str]]] = []
    near_pairs = 0
    for sample in held_out:
        key = fingerprint(sample.previous, sample.current)
        duplicates += int(key in known or key in unseen)
        unseen.add(key)
        tokens = shingles(key)
        if tokens:
            prior = train_shingles + [
                s for family, s in evaluation_shingles if family != sample.group
            ]
            for other in prior:
                if not other or min(len(tokens), len(other)) < 0.9 * max(len(tokens), len(other)):
                    continue
                near_pairs += int(len(tokens & other) >= 0.9 * len(tokens | other))
        evaluation_shingles.append((sample.group, tokens))
    if duplicates or near_pairs:
        raise ValueError("normalized evaluation overlap")
    return {
        "reference_pairs": len(known),
        "unique_final_pairs": len(unseen),
        "exact_normalized_overlap": duplicates,
        "cross_family_near_pairs_at_0_9": near_pairs,
    }
