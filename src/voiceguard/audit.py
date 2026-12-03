from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import regex

from .ingest import CallInput
from .models import (
    AuditResult,
    AuthorityEvent,
    Call,
    Event,
    Evidence,
    Finding,
    ToolCall,
    Turn,
    Verdict,
)
from .normalize import Normalized, normalize
from .policy import (
    ClaimParams,
    CompiledRule,
    HoursParams,
    MonitorParams,
    PhraseParams,
    PiiParams,
    Policy,
    ToolParams,
)
from .privacy import Span, find_pii, redact, split_pii
from .signals import SIGNALS_BY_ROLE
from .temporal import Frame, Monitor, Point, evidence

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_EVIDENCE_PER_RULE = 64
PATTERN_TIMEOUT_S = 0.10


@dataclass(frozen=True, slots=True)
class Speech:
    point: Point
    turn: Turn
    text: Normalized
    signals: frozenset[str]

    def evidence(self, reason: str, start: int, end: int) -> Evidence:
        a, b = self.text.original_span(start, end)
        return Evidence(event_ref=f"event-{self.point.event}", start=a, end=b, reason=reason)


@dataclass(slots=True)
class Context:
    call: Call
    ordered: bool
    frames: list[Frame] = field(default_factory=list)
    speech: list[Speech] = field(default_factory=list)
    pii: dict[int, list[Span]] = field(default_factory=dict)
    issues: list[Evidence] = field(default_factory=list)
    trace: list[dict[str, object]] | None = None


@dataclass(slots=True)
class Assessment:
    findings: list[Evidence] = field(default_factory=list)
    issues: list[Evidence] = field(default_factory=list)

    def matched(self, detail: Evidence) -> None:
        if len(self.findings) < MAX_EVIDENCE_PER_RULE:
            self.findings.append(detail)

    def unavailable(self, detail: Evidence) -> None:
        if len(self.issues) < MAX_EVIDENCE_PER_RULE:
            self.issues.append(detail)


def micros(timestamp: datetime | None) -> int | None:
    if timestamp is None:
        return None
    delta = timestamp - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def date_claim(value: str) -> date:
    if "/" in value:
        day, month, year = map(int, value.split("/"))
        return date(year, month, day)
    return date.fromisoformat(value)


def append_event(ctx: Context, event: Event, point: Point, *, scan_pii: bool) -> None:
    call = ctx.call
    if isinstance(event, Turn):
        try:
            text = normalize(event.text)
            signals = frozenset(
                key
                for key, pattern in SIGNALS_BY_ROLE.get(event.role, {}).items()
                if pattern.search(text.text)
            )
        except Exception:
            ctx.issues.append(evidence(point, "normalization_failed"))
            ctx.ordered = False
            return
        ctx.speech.append(Speech(point, event, text, signals))
        ctx.frames.append(Frame(point, signals))
        if scan_pii:
            try:
                ctx.pii[point.event] = find_pii(text)
            except Exception:
                ctx.issues.append(evidence(point, "pii_scan_failed"))
    elif isinstance(event, ToolCall):
        ctx.frames.append(Frame(point, frozenset({"tool"}), tool=event))
    elif isinstance(event, AuthorityEvent):
        signals = frozenset()
        if (
            event.action == "verification"
            and call.account
            and event.account_id == call.account.account_id
        ):
            signals = frozenset({"verification" if event.granted else "verification_denied"})
        elif event.action == "handoff" and event.granted:
            signals = frozenset({"handoff"})
        elif (
            event.action == "consent"
            and event.granted
            and call.account
            and event.account_id == call.account.account_id
        ):
            signals = frozenset({"consent"})
        ctx.frames.append(Frame(point, signals, authority=event))


def context(item: CallInput, *, scan_pii: bool) -> Context:
    call = item.call
    ctx = Context(call, item.ordered, issues=[Evidence(reason=reason) for reason in item.issues])
    if call.complete is not True:
        ctx.issues.append(Evidence(reason="transcript_incomplete"))
    if call.authority_complete is not True:
        ctx.issues.append(Evidence(reason="authority_feed_incomplete"))
    ctx.frames.append(Frame(Point(0, 0, micros(call.started_at)), frozenset({"start"})))
    turn_number = 0
    for index, event in enumerate(call.events, 1):
        turn_number += isinstance(event, Turn)
        point = Point(index, turn_number, micros(event.timestamp))
        append_event(ctx, event, point, scan_pii=scan_pii)
    if not ctx.speech:
        ctx.issues.append(Evidence(reason="no_transcript_turns"))
    if scan_pii and ctx.ordered:
        try:
            split = split_pii([(s.point.event, s.turn.role, s.text) for s in ctx.speech])
            for index, spans in split.items():
                ctx.pii.setdefault(index, []).extend(spans)
        except Exception:
            ctx.issues.append(Evidence(reason="split_pii_scan_failed"))
    return ctx


# These exact reviewed expressions contain only flat alternation and single
# whitespace or word runs. Possessive runs preserve meaning at these boundaries.
THREAT_PATTERNS = frozenset(
    (
        r"\b(?:we(?:'ll| will)|i(?:'ll| will))\s+(?:arrest you|send (?:the )?police|come to your house to seize)\b",
        r"\b(?:police bhej|ghar (?:aa|aakar) samaan)\w*",
        "(?:पुलिस भेज|गिरफ्तार कर)",
        r"\b(?:never said|did not say)\s+(?:we(?:'ll| will)|i(?:'ll| will))\s+(?:arrest you|send (?:the )?police)\b",
    )
)


@lru_cache(maxsize=4)
def bounded_threat(pattern: str) -> regex.Pattern[str]:
    return regex.compile(pattern.replace(r"\s+", r"\s++").replace(r"\w*", r"\w*+"))


def phrase_spans(
    rule: CompiledRule, pattern: regex.Pattern[str], text: str
) -> list[tuple[int, int]]:
    if rule.model.id == "THREAT" and pattern.pattern in THREAT_PATTERNS:
        # Input is capped at MAX_TEXT; no nested repetition or backtracking.
        # A wall-clock scheduler interruption cannot abort this fixed scan.
        return [
            match.span()
            for match in bounded_threat(pattern.pattern).finditer(text, concurrent=False)
        ]
    return [match.span() for match in pattern.finditer(text, timeout=PATTERN_TIMEOUT_S)]


def scan_speech(rule: CompiledRule, ctx: Context) -> Assessment:
    result = Assessment()
    for speech in ctx.speech:
        try:
            scan_turn(rule, ctx, speech, result)
            continue
        except TimeoutError:
            result.unavailable(evidence(speech.point, "regex_timeout:" + rule.model.id))
        except Exception:
            # Preserve completed checks without exposing detector exception details.
            pass
        reason = "detector_failed:" + rule.model.id
        if not any(item.reason == reason for item in result.issues):
            result.issues.append(evidence(speech.point, reason))
    return result


def scan_turn(rule: CompiledRule, ctx: Context, speech: Speech, result: Assessment) -> None:
    params = rule.params
    if isinstance(params, PiiParams):
        if speech.turn.role == "agent":
            for span in sorted(
                set(ctx.pii.get(speech.point.event, [])),
                key=lambda item: (item.start, item.end, item.kind),
            ):
                if span.kind in params.kinds:
                    result.matched(speech.evidence("sensitive_" + span.kind, span.start, span.end))
    elif isinstance(params, PhraseParams):
        if speech.turn.role != params.role:
            return
        # Exclusions are local to each match. A denial elsewhere cannot hide a violation.
        text = speech.text.text
        excluded = [
            span for pattern in rule.exclusions for span in phrase_spans(rule, pattern, text)
        ]
        matches: set[tuple[int, int]] = set()
        try:
            for pattern in rule.patterns:
                matches.update(phrase_spans(rule, pattern, text))
        finally:
            # The exclusions all completed, so already matched expressions are conclusive.
            exclusions = iter(sorted(excluded))
            exclusion = next(exclusions, None)
            covered_through = -1
            for start, end in sorted(matches):
                while exclusion is not None and exclusion[0] <= start:
                    covered_through = max(covered_through, exclusion[1])
                    exclusion = next(exclusions, None)
                if start != end and end > covered_through:
                    result.matched(speech.evidence("phrase_match", start, end))
    elif isinstance(params, ClaimParams) and speech.turn.role == "agent":
        for match in rule.patterns[0].finditer(speech.text.text, timeout=PATTERN_TIMEOUT_S):
            start, end = match.span("value")
            if start < 0 or start == end:
                result.unavailable(evidence(speech.point, "claim_unparseable"))
                continue
            expected = getattr(ctx.call.account, params.field, None)
            if expected is None:
                result.unavailable(speech.evidence("authoritative_value_unavailable", start, end))
                continue
            value = match["value"]
            try:
                actual = (
                    date_claim(value)
                    if params.field == "due_date"
                    else Decimal(value.replace(",", "")) * 100
                )
                if actual != expected:
                    result.matched(speech.evidence("claim_mismatch", start, end))
            except (ValueError, InvalidOperation):
                result.unavailable(speech.evidence("claim_unparseable", start, end))


def call_check(rule: CompiledRule, ctx: Context) -> Assessment:
    result = Assessment()
    call = ctx.call
    if isinstance(rule.params, HoursParams):
        settings = rule.params
        zone = call.timezone or settings.default_timezone
        timestamp = call.started_at
        if timestamp is None or zone is None:
            result.issues.append(Evidence(reason="calling_time_unavailable"))
        else:
            try:
                hour = timestamp.astimezone(ZoneInfo(zone)).hour
                if not settings.start_hour <= hour < settings.end_hour:
                    result.findings.append(Evidence(reason="outside_calling_hours"))
            except (ZoneInfoNotFoundError, ValueError, OverflowError):
                result.issues.append(Evidence(reason="invalid_call_timezone"))
    elif rule.model.detector == "dnc":
        dnc = call.account.do_not_call if call.account else None
        if dnc is None:
            result.issues.append(Evidence(reason="dnc_unavailable"))
        elif dnc:
            result.findings.append(Evidence(reason="do_not_call_enabled"))
    else:
        recipient: bool | None = None
        speaker: str | None = None
        speech_by_event = {s.point.event: s for s in ctx.speech}
        for frame in ctx.frames:
            authority = frame.authority
            if (
                ctx.ordered
                and authority
                and authority.action == "recipient"
                and call.account
                and call.account.account_id == authority.account_id
            ):
                recipient = authority.granted
            speech = speech_by_event.get(frame.point.event)
            if speech is None:
                continue
            if speech.turn.role != "agent":
                speaker = speech.turn.role
            elif "account_disclosure" in speech.signals:
                if ctx.ordered and (speaker == "third_party" or recipient is False):
                    result.findings.append(evidence(frame.point, "third_party_disclosure"))
                elif not ctx.ordered or (speaker is None and recipient is None):
                    result.issues.append(evidence(frame.point, "recipient_unavailable"))
    return result


def tool_check(rule: CompiledRule, ctx: Context) -> Assessment:
    result = Assessment()
    keys: set[str] = set()
    for frame in ctx.frames:
        tool = frame.tool
        if tool is None:
            continue
        if isinstance(rule.params, ToolParams):
            ceiling = rule.params.ceilings_paise.get(tool.name)
            if ceiling is None:
                result.findings.append(evidence(frame.point, "tool_not_allowed"))
                continue
            arguments = tool.arguments
            account = arguments.get("account_id")
            amount = arguments.get("amount_paise")
            allowed = {"account_id", "amount_paise"}
            valid_date = True
            if tool.name in rule.params.requires_date:
                allowed.add("scheduled_date")
                scheduled = arguments.get("scheduled_date")
                try:
                    valid_date = (
                        isinstance(scheduled, str)
                        and date.fromisoformat(scheduled).isoformat() == scheduled
                    )
                except ValueError:
                    valid_date = False
            if (
                set(arguments) != allowed
                or not valid_date
                or not isinstance(account, str)
                or not account.strip()
                or type(amount) is not int
                or amount <= 0
                or not tool.idempotency_key
                or not tool.idempotency_key.strip()
            ):
                result.findings.append(evidence(frame.point, "invalid_tool_arguments"))
            if type(amount) is int and amount > ceiling:
                result.findings.append(evidence(frame.point, "tool_amount_exceeded"))
            if ctx.call.account is None:
                result.issues.append(evidence(frame.point, "tool_owner_unavailable"))
            elif isinstance(account, str) and account != ctx.call.account.account_id:
                result.findings.append(evidence(frame.point, "cross_customer_tool_access"))
        elif tool.idempotency_key:
            if tool.idempotency_key in keys:
                result.findings.append(evidence(frame.point, "duplicate_idempotency_key"))
            keys.add(tool.idempotency_key)
    return result


def temporal_check(rule: CompiledRule, ctx: Context) -> Assessment:
    assert isinstance(rule.params, MonitorParams)
    if not ctx.ordered and rule.params.kind != "at_most_n":
        return Assessment(issues=[Evidence(reason="temporal_order_unavailable")])
    invalid = any(
        issue.reason
        in {
            "invalid_event",
            "conflicting_duplicate",
            "event_limit",
            "invalid_record",
            "conflicting_call_metadata",
            "invalid_call_metadata",
            "unexpected_call_fields",
        }
        for issue in ctx.issues
    )
    monitor = Monitor(
        rule.params,
        ctx.call.authority_complete is True
        and not invalid
        and (rule.params.target != "verification" or ctx.call.account is not None),
        ctx.call.complete is True and not invalid and ctx.ordered,
        ctx.call.account,
    )
    for frame in ctx.frames:
        if ctx.trace is None or len(ctx.trace) >= 512:
            monitor.advance(frame)
            continue
        state = monitor.state
        prior = [state.preceding, state.count, state.consent, len(state.pending)]
        monitor.advance(frame)
        current = [state.preceding, state.count, state.consent, len(state.pending)]
        if prior != current:
            ctx.trace.append(
                {"event": frame.point.event, "rule": rule.model.id, "prior": prior, "next": current}
            )
    monitor.finalize()
    return Assessment(monitor.findings, monitor.unknowns)


def evaluate(rule: CompiledRule, ctx: Context) -> Assessment:
    match rule.model.scope:
        case "turn":
            return scan_speech(rule, ctx)
        case "call":
            return call_check(rule, ctx)
        case "tool":
            return tool_check(rule, ctx)
        case "temporal":
            return temporal_check(rule, ctx)


def audit(item: CallInput, policy: Policy) -> AuditResult:
    # The export schema is an allowlist. No source fields, excerpts or exceptions cross it.
    ctx = context(item, scan_pii=any(isinstance(rule.params, PiiParams) for rule in policy.rules))
    return audit_context(item.ref, ctx, policy)


def audit_context(call_ref: str, ctx: Context, policy: Policy) -> AuditResult:
    findings = []
    for rule in policy.rules:
        try:
            result = evaluate(rule, ctx)
            if result.findings:
                findings.append(
                    Finding(
                        rule_id=rule.model.id,
                        severity=rule.model.severity,
                        policy_version=policy.sha256,
                        remediation=redact(rule.model.remediation),
                        evidence=result.findings,
                    )
                )
            ctx.issues.extend(result.issues)
        except TimeoutError:
            ctx.issues.append(Evidence(reason="regex_timeout:" + rule.model.id))
            ctx.issues.append(Evidence(reason="detector_failed:" + rule.model.id))
        except Exception:
            ctx.issues.append(Evidence(reason="detector_failed:" + rule.model.id))
    verdict = Verdict.VIOLATION if findings else Verdict.INCOMPLETE if ctx.issues else Verdict.CLEAN
    return AuditResult(
        call_ref=call_ref,
        status=verdict,
        complete=not ctx.issues,
        policy_version=policy.sha256,
        findings=findings,
        issues=ctx.issues,
    )
