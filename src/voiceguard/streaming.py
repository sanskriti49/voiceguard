"""Sequence-watermarked streaming with incremental rule and contextual state."""

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator

from .audit import Assessment, Context, Speech, append_event, evaluate, micros
from .corpus import CATEGORY_BY_RULE
from .hybrid import CpuAudit, Work
from .ingest import CallInput, digest
from .learning import Model
from .models import (
    MAX_EVENTS,
    Account,
    AuthorityEvent,
    Call,
    Event,
    EventBase,
    Evidence,
    Identifier,
    StrictModel,
    ToolCall,
    Turn,
)
from .policy import CompiledRule, MonitorParams, PiiParams
from .privacy import Span, split_pii
from .safe_export import Projection, project_normalized
from .temporal import Frame, Monitor, Point, evidence
from .verdict import Signal

StreamId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Window = Annotated[int, Field(ge=0, le=MAX_EVENTS)]


class Start(StrictModel):
    type: Literal["start"]
    stream: StreamId
    call_id: Identifier
    account: Account | None = None
    agent_id: Identifier | None = None
    timezone: Identifier | None = None
    started_at: datetime | None = None
    authority_complete: bool = False
    first_sequence: Annotated[int, Field(ge=0, le=10**9 - MAX_EVENTS)] = 0

    @field_validator("started_at")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        return EventBase.aware(value)


class TurnMessage(StrictModel):
    type: Literal["event"]
    stream: StreamId
    event: Event


class FinishMessage(StrictModel):
    type: Literal["finish"]
    stream: StreamId
    watermark: Annotated[int, Field(ge=0, le=10**9)]


Message = Annotated[Start | TurnMessage | FinishMessage, Field(discriminator="type")]
MESSAGES: TypeAdapter[Message] = TypeAdapter(Message)


class StreamError(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(slots=True)
class Slot:
    rule: CompiledRule
    base: Monitor
    overlay: Monitor | None
    denials: set[tuple[str | None, str]] = field(default_factory=set)


@dataclass(slots=True)
class LiveCall:
    start: Start
    cpu: CpuAudit
    reorder: int
    call: Call = field(init=False)
    next_sequence: int = field(init=False)
    pending: dict[int, Event] = field(default_factory=dict)
    accepted: dict[int, str] = field(default_factory=dict)
    identifiers: dict[str, int] = field(default_factory=dict)
    issues: list[Evidence] = field(default_factory=list)
    slots: list[Slot] = field(default_factory=list)
    observed: dict[str, list[Evidence]] = field(default_factory=dict)
    speech: deque[Speech] = field(default_factory=lambda: deque(maxlen=5))
    projections: dict[int, Projection] = field(default_factory=dict)
    recent_spans: dict[int, set[Span]] = field(default_factory=dict)
    projection_failures: set[int] = field(default_factory=set)
    tools: set[str] = field(default_factory=set)
    contextual: list[Signal] = field(default_factory=list)
    distress: dict[str, float] = field(default_factory=dict)
    trace: list[dict[str, object]] = field(default_factory=list)
    touched: float = field(default_factory=monotonic)
    transcript_turns: int = 0
    last_timestamp: int | None = None
    last_speaker: Speech | None = None
    recipient: Frame | None = None
    closed: Work | None = None
    recovery: tuple[int, dict[str, object]] | None = None

    def __post_init__(self) -> None:
        self.call = Call.model_construct(
            **self.start.model_dump(exclude={"type", "stream", "first_sequence", "account"}),
            account=self.start.account,
            events=[],
            complete=True,
        )
        self.next_sequence = self.start.first_sequence
        begin = Frame(Point(0, 0, micros(self.call.started_at)), frozenset({"start"}))
        for rule in self.cpu.policy.rules:
            params = rule.params
            if isinstance(params, MonitorParams):
                available = self.start.authority_complete and (
                    params.target != "verification" or self.call.account is not None
                )
                base = Monitor(params, available, True, self.call.account)
                base.advance(begin)
                overlay = None
                if (
                    params.kind == "require_handoff_after"
                    and params.trigger == "distress"
                    and self.cpu.model
                ):
                    overlay = Monitor(params, available, True, self.call.account)
                    overlay.advance(begin)
                self.slots.append(Slot(rule, base, overlay))
            elif rule.model.detector in {"hours", "dnc"}:
                self.check(rule, Context(self.call, True))

    @property
    def watermark(self) -> int:
        return self.next_sequence - 1

    def record_issue(self, reason: str, point: Point | None = None) -> None:
        detail = evidence(point, reason) if point else Evidence(reason=reason)
        if detail not in self.issues and len(self.issues) < MAX_EVENTS:
            self.issues.append(detail)

    def offer(self, event: Event) -> str:
        if self.closed:
            raise StreamError("stream_closed")
        if event.sequence is None:
            raise StreamError("sequence_required", 422)
        seq = event.sequence
        fingerprint = digest(event.model_dump(mode="json"))
        if seq in self.accepted or seq in self.pending:
            existing = self.accepted.get(seq)
            if existing is None:
                existing = digest(self.pending[seq].model_dump(mode="json"))
            if existing == fingerprint:
                self.touched = monotonic()
                return "duplicate"
            self.record_issue("stream_conflict")
            raise StreamError("event_conflict")
        if seq < self.next_sequence:
            raise StreamError("late_event")
        if seq - self.start.first_sequence >= MAX_EVENTS:
            raise StreamError("stream_event_limit", 413)
        if seq - self.next_sequence > self.reorder:
            raise StreamError("reorder_buffer_full", 429)
        if event.event_id and event.event_id in self.identifiers:
            self.record_issue("stream_conflict")
            raise StreamError("event_identity_conflict")
        if event.event_id:
            self.identifiers[event.event_id] = seq
        self.touched = monotonic()
        self.pending[seq] = event
        while self.next_sequence in self.pending:
            current = self.pending.pop(self.next_sequence)
            self.accepted[self.next_sequence] = digest(current.model_dump(mode="json"))
            self.next_sequence += 1
            self.accept(current)
            if self.recovery and self.watermark == self.recovery[0]:
                if self.monitor_checkpoint() != self.recovery[1]:
                    self.record_issue("redis_checkpoint_mismatch")
                self.recovery = None
        return "buffered" if seq in self.pending else "accepted"

    def record(self, rule: CompiledRule, result: Assessment) -> None:
        entries = self.observed.setdefault(rule.model.id, [])
        for entry in result.findings:
            if entry not in entries and len(entries) < 64:
                entries.append(entry)
        for issue in result.issues:
            if issue not in self.issues and len(self.issues) < MAX_EVENTS:
                self.issues.append(issue)

    def check(self, rule: CompiledRule, context: Context) -> None:
        try:
            self.record(rule, evaluate(rule, context))
        except Exception:
            self.record_issue("detector_failed:" + rule.model.id)

    def accept(self, event: Event) -> None:
        self.call.events.append(event)
        self.transcript_turns += isinstance(event, Turn)
        stamp = micros(event.timestamp)
        point = Point(len(self.call.events), self.transcript_turns, stamp)
        if isinstance(event, Turn):
            self.projections[point.event] = Projection("[redacted]", [])
        if stamp is not None and self.last_timestamp is not None and stamp < self.last_timestamp:
            self.record_issue("timestamp_order_conflict", point)
        if stamp is not None:
            self.last_timestamp = stamp
        ctx = Context(self.call, True)
        append_event(ctx, event, point, scan_pii=True)
        self.issues.extend(ctx.issues)
        if not ctx.frames:
            return
        frame = ctx.frames[0]
        if isinstance(event, AuthorityEvent) and event.action == "recipient":
            account = self.call.account
            if account is not None and event.account_id == account.account_id:
                self.recipient = frame
        for rule in self.cpu.policy.rules:
            if rule.model.detector == "third_party" and ctx.speech:
                recent = ctx.speech[0]
                speech = ([self.last_speaker] if self.last_speaker else []) + [recent]
                frames = [self.recipient] if self.recipient else []
                if self.last_speaker:
                    frames.append(Frame(self.last_speaker.point, self.last_speaker.signals))
                frames.append(frame)
                self.check(rule, Context(self.call, True, frames, speech))
            elif rule.model.scope == "tool" and isinstance(event, ToolCall):
                if rule.model.detector == "tool_duplicate":
                    if event.idempotency_key and event.idempotency_key in self.tools:
                        self.record(
                            rule, Assessment([evidence(point, "duplicate_idempotency_key")])
                        )
                else:
                    self.check(rule, ctx)
            elif (
                rule.model.scope == "turn" and ctx.speech and not isinstance(rule.params, PiiParams)
            ):
                self.check(rule, ctx)
        if isinstance(event, ToolCall) and event.idempotency_key:
            self.tools.add(event.idempotency_key)
        probability = None
        if ctx.speech:
            recent = ctx.speech[0]
            if point.event not in ctx.pii or any(i.reason == "pii_scan_failed" for i in ctx.issues):
                self.projection_failures.add(point.event)
            probability = self.score(recent)
            self.speech.append(recent)
            if recent.turn.role != "agent":
                self.last_speaker = recent
            self.scan_private(ctx)
        for slot in self.slots:
            try:
                if slot.overlay:
                    augmented = (
                        replace(frame, signals=frame.signals | {"distress"})
                        if probability is not None
                        else frame
                    )
                    slot.overlay.advance(augmented)
                    if probability is not None:
                        self.distress[f"event-{point.event}"] = probability
                state = slot.base.state
                before = (state.preceding, state.count, state.consent, len(state.pending))
                prior_count = len(slot.base.findings)
                slot.base.advance(frame)
                for item in slot.base.findings[prior_count:]:
                    if (item.reason == "prerequisite_missing" and before[0] == "deny") or (
                        item.reason == "scoped_consent_missing" and before[2] == "deny"
                    ):
                        slot.denials.add((item.event_ref, item.reason))
                after = (state.preceding, state.count, state.consent, len(state.pending))
                if before != after and len(self.trace) < 512:
                    self.trace.append(
                        {
                            "event": point.event,
                            "rule": slot.rule.model.id,
                            "prior": list(before),
                            "next": list(after),
                        }
                    )
            except Exception:
                self.record_issue("detector_failed:" + slot.rule.model.id, point)

    def scan_private(self, ctx: Context) -> None:
        latest = self.speech[-1].point.event
        retained = {s.point.event for s in self.speech}
        self.recent_spans = {i: spans for i, spans in self.recent_spans.items() if i in retained}
        self.recent_spans.setdefault(latest, set()).update(ctx.pii.get(latest, []))
        try:
            matches = split_pii([(s.point.event, s.turn.role, s.text) for s in self.speech])
            for index, spans in matches.items():
                self.recent_spans.setdefault(index, set()).update(spans)
            pii = {i: list(spans) for i, spans in self.recent_spans.items()}
            for speech in self.speech:
                index = speech.point.event
                if index in (matches.keys() | {latest}) and index not in self.projection_failures:
                    self.projections[index] = project_normalized(speech.text, pii.get(index, []))
            window = Context(self.call, True, speech=list(self.speech), pii=pii)
            for rule in self.cpu.policy.rules:
                if isinstance(rule.params, PiiParams):
                    self.check(rule, window)
        except Exception:
            for index in retained:
                self.projections[index] = Projection("[redacted]", [])
            self.projection_failures.update(retained)
            self.record_issue("split_pii_scan_failed")

    def monitor_checkpoint(self) -> dict[str, object]:
        return {
            slot.rule.model.id: {
                "preceding": slot.base.state.preceding,
                "consent": slot.base.state.consent,
                "consent_used": slot.base.state.consent_used,
                "count": slot.base.state.count,
                "pending": [p.point.event for p in slot.base.state.pending],
            }
            for slot in self.slots
        }

    def score(self, recent: Speech) -> float | None:
        model = self.cpu.model
        self.contextual.extend(self.cpu.audio(recent))
        if model is None or not self.cpu.contextual_applies(recent.turn):
            return None
        try:
            prepared = isinstance(model, Model)
            previous = " ".join(
                s.turn.role + " " + (s.text.text if prepared else s.turn.text)
                for s in list(self.speech)[-2:]
            )
            row = (recent.turn.role, previous, recent.text.text if prepared else recent.turn.text)
            scores = (
                model.predict_prepared([row]) if isinstance(model, Model) else model.predict([row])
            )
            found, probability = self.cpu.score_turn(
                recent, scores[0], {r.model.id for r in self.cpu.policy.rules}, previous
            )
            self.contextual.extend(found)
            return probability
        except Exception:
            self.record_issue("tier1_failed", recent.point)
            return None

    def snapshot(self, *, final: bool = False) -> Work:
        outputs = list(self.contextual)
        issues = list(self.issues)
        if not self.start.authority_complete:
            issues.append(Evidence(reason="authority_feed_incomplete"))
        if not self.transcript_turns:
            issues.append(Evidence(reason="no_transcript_turns"))
        if not final or not self.call.complete:
            issues.append(Evidence(reason="transcript_incomplete"))
        monitors = {slot.rule.model.id: slot for slot in self.slots}
        for rule in self.cpu.policy.rules:
            items = self.observed.get(rule.model.id, [])
            slot = monitors.get(rule.model.id)
            if slot:
                # On interrupted input, absence of a future event is unavailable.
                absence = {
                    "obligation_unresolved",
                    "prerequisite_missing",
                    "scoped_consent_missing",
                }
                incomplete = final and not self.call.complete
                items = [
                    item
                    for item in slot.base.findings
                    if (
                        final
                        and not incomplete
                        or item.reason not in absence
                        or (item.event_ref, item.reason) in slot.denials
                    )
                ]
                issues.extend(slot.base.unknowns)
                if slot.overlay:
                    for item in slot.overlay.findings:
                        confidence = self.distress.get(item.event_ref or "")
                        if confidence is not None and not incomplete:
                            outputs.append(
                                Signal(
                                    category="distress",
                                    rule_id=rule.model.id,
                                    severity=rule.model.severity,
                                    confidence=confidence,
                                    actionable=self.cpu.promote_contextual,
                                    sources=("tier1",),
                                    evidence=item,
                                )
                            )
                    issues.extend(
                        item for item in slot.overlay.unknowns if item.event_ref in self.distress
                    )
            for item in items:
                outputs.append(
                    Signal(
                        category=CATEGORY_BY_RULE.get(rule.model.id, rule.model.id),
                        rule_id=rule.model.id,
                        severity=rule.model.severity,
                        confidence=1.0,
                        confirmed=True,
                        actionable=True,
                        sources=("tier0",),
                        evidence=item,
                    )
                )
        return Work(
            "stream",
            self.cpu.policy.sha256,
            self.cpu.model_version,
            outputs,
            issues,
            projections=self.projections if final else {},
        )

    def finish(self, watermark: int, *, interrupted: bool = False) -> tuple[CallInput, Work]:
        if watermark != self.watermark and not interrupted:
            raise StreamError("missing_sequence")
        if self.closed:
            return CallInput(
                "stream", self.call, True, tuple(i.reason for i in self.issues)
            ), self.closed
        if self.pending and not interrupted:
            raise StreamError("missing_sequence")
        if not self.call.events:
            raise StreamError("empty_stream", 422)
        self.call.complete = not interrupted and not any(
            issue.reason
            in {"stream_conflict", "timestamp_order_conflict", "redis_checkpoint_mismatch"}
            for issue in self.issues
        )
        if interrupted:
            self.record_issue("stream_idle_timeout")
            if self.pending:
                self.record_issue("unapplied_sequence_gap")
        for slot in self.slots:
            slot.base.finalize()
            if slot.overlay:
                slot.overlay.finalize()
        self.closed = self.snapshot(final=True)
        return CallInput(
            "stream", self.call, True, tuple(i.reason for i in self.issues)
        ), self.closed
