"""Evidence-level aggregation shared by all audit tiers."""

from enum import StrEnum
from math import prod

from pydantic import Field

from .models import Evidence, Severity, StrictModel


class Outcome(StrEnum):
    CLEAN = "CLEAN"
    REVIEW = "REVIEW"
    VIOLATION = "VIOLATION"
    CRITICAL = "CRITICAL"
    UNAUDITED = "UNAUDITED"


class Signal(StrictModel):
    category: str
    rule_id: str
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    confirmed: bool = False
    actionable: bool = False
    sources: tuple[str, ...]
    evidence: Evidence


class HybridResult(StrictModel):
    call_ref: str
    status: Outcome
    complete: bool
    risk: float
    policy_version: str
    model_version: str | None
    findings: list[Signal]
    issues: list[Evidence]


WEIGHTS = {"low": 0.1, "medium": 0.25, "high": 0.5, "critical": 0.8}


def needs_adjudication(finding: Signal) -> bool:
    return not finding.confirmed or finding.severity == "critical"


def evidence_key(finding: Signal) -> tuple[object, ...]:
    ev = finding.evidence
    return (finding.category, finding.rule_id, ev.event_ref, ev.start, ev.end, ev.reason)


def aggregate(
    call_ref: str,
    policy: str,
    model: str | None,
    findings: list[Signal],
    issues: list[Evidence],
    *,
    audited: bool = True,
) -> HybridResult:
    merged: dict[tuple[object, ...], Signal] = {}
    anchors: dict[tuple[str, str], dict[tuple[object, ...], float]] = {}
    for finding in findings:
        event_ref = finding.evidence.event_ref
        if finding.confirmed and event_ref is not None:
            entries = anchors.setdefault((finding.category, event_ref), {})
            identity = evidence_key(finding)
            entries[identity] = max(entries.get(identity, 0), WEIGHTS[finding.severity])
    for finding in findings:
        evidence = finding.evidence
        key = evidence_key(finding)
        if (
            not finding.confirmed
            and "metadata" not in finding.sources
            and evidence.event_ref is not None
            and evidence.start is None
            and evidence.end is None
            and "context_cue" not in finding.sources
        ):
            anchored = anchors.get((finding.category, evidence.event_ref), {})
            if len(anchored) == 1:
                anchor, severity = next(iter(anchored.items()))
                if severity >= WEIGHTS[finding.severity]:
                    key = anchor
        previous = merged.get(key)
        if previous is None:
            merged[key] = finding
        else:
            primary = (
                previous
                if (previous.confirmed, previous.confidence)
                >= (finding.confirmed, finding.confidence)
                else finding
            )
            merged[key] = primary.model_copy(
                update={
                    "sources": tuple(sorted(set(previous.sources) | set(finding.sources))),
                    "confirmed": previous.confirmed or finding.confirmed,
                    "actionable": previous.actionable or finding.actionable,
                }
            )
    unique = list(merged.values())
    by_category: dict[str, float] = {}
    for finding in unique:
        weight = WEIGHTS[finding.severity] * finding.confidence
        by_category[finding.category] = max(by_category.get(finding.category, 0), weight)
    risk = round(100 * (1 - prod(1 - by_category[category] for category in sorted(by_category))), 2)
    if any(f.confirmed and f.severity == "critical" for f in unique):
        status = Outcome.CRITICAL
    elif any(f.actionable for f in unique):
        status = Outcome.VIOLATION
    elif not audited:
        status = Outcome.UNAUDITED
    elif unique or issues:
        status = Outcome.REVIEW
    else:
        status = Outcome.CLEAN
    return HybridResult(
        call_ref=call_ref,
        status=status,
        complete=audited and not issues,
        risk=risk,
        policy_version=policy,
        model_version=model,
        findings=unique,
        issues=issues,
    )
