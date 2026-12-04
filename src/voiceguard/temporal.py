from dataclasses import dataclass, field
from typing import Literal

from .models import MAX_EVENTS, Account, AuthorityEvent, Evidence, ToolCall
from .policy import MonitorParams

StateValue = Literal["unknown", "allow", "deny"]
AUTHORITY_SIGNALS = frozenset({"verification", "verification_denied", "handoff", "consent"})


@dataclass(frozen=True, slots=True)
class Point:
    event: int
    turn: int
    micros: int | None


@dataclass(slots=True)
class Pending:
    point: Point
    uncertain: bool = False


@dataclass(slots=True)
class MonitorState:
    preceding: StateValue = "unknown"
    count: int = 0
    consent: StateValue = "unknown"
    consent_cap: int | None = None
    # Paise already drawn against the latest consent grant. Each idempotency key
    # draws once, so a retried invocation does not consume the budget twice.
    consent_used: int = 0
    consent_keys: list[str] = field(default_factory=list)
    pending: list[Pending] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Frame:
    point: Point
    signals: frozenset[str]
    authority: AuthorityEvent | None = None
    tool: ToolCall | None = None


def evidence(point: Point, reason: str) -> Evidence:
    return Evidence(event_ref=f"event-{point.event}" if point.event else None, reason=reason)


@dataclass(slots=True)
class Monitor:
    config: MonitorParams
    authority_complete: bool
    transcript_complete: bool
    account: Account | None
    state: MonitorState = field(default_factory=MonitorState)
    findings: list[Evidence] = field(default_factory=list)
    unknowns: list[Evidence] = field(default_factory=list)

    def advance(self, frame: Frame) -> None:
        config = self.config
        signals = frame.signals
        if config.kind == "must_precede":
            if config.trigger in signals and self.state.preceding != "allow":
                if self.state.preceding == "deny" or (
                    self.authority_complete
                    if config.target in AUTHORITY_SIGNALS
                    else self.transcript_complete
                ):
                    self.findings.append(evidence(frame.point, "prerequisite_missing"))
                else:
                    self.unknowns.append(evidence(frame.point, "prerequisite_unavailable"))
            if config.target in signals:
                self.state.preceding = "allow"
            if config.cancel in signals:
                self.state.preceding = "deny"
        elif config.kind == "never_after":
            if config.target in signals and self.state.preceding == "allow":
                self.findings.append(evidence(frame.point, "prohibited_after_trigger"))
            if config.trigger in signals:
                self.state.preceding = "allow"
        elif config.kind == "at_most_n" and config.trigger in signals:
            assert config.limit is not None
            self.state.count += 1
            if self.state.count > config.limit:
                self.findings.append(evidence(frame.point, "count_exceeded"))
        elif config.kind in {"within", "require_handoff_after"}:
            self.deadlines(frame)
        elif config.kind == "require_consent_before":
            self.consent(frame)

    def deadlines(self, frame: Frame) -> None:
        config = self.config
        assert config.limit is not None
        retained: list[Pending] = []
        for pending in self.state.pending:
            elapsed = None
            if config.unit == "turns":
                elapsed = frame.point.turn - pending.point.turn
                limit = config.limit
            else:
                limit = config.limit * 1_000_000
                if frame.point.micros is not None and pending.point.micros is not None:
                    elapsed = frame.point.micros - pending.point.micros
            if elapsed is not None and elapsed > limit:
                self.unresolved(pending, expired=True)
            elif config.target in frame.signals and elapsed is not None and elapsed >= 0:
                continue
            else:
                if config.target in frame.signals:
                    pending.uncertain = True
                retained.append(pending)
        if config.trigger in frame.signals:
            if len(retained) >= MAX_EVENTS + 1:
                raise ValueError("monitor event limit")
            retained.append(Pending(frame.point))
        self.state.pending = retained

    def consent(self, frame: Frame) -> None:
        event = frame.authority
        if (
            event
            and event.action == "consent"
            and event.scope == self.config.tool
            and self.account
            and event.account_id == self.account.account_id
        ):
            self.state.consent = "allow" if event.granted else "deny"
            self.state.consent_cap = event.max_amount_paise
            self.state.consent_used = 0
            self.state.consent_keys = []
        tool = frame.tool
        if tool is None or tool.name != self.config.tool:
            return
        amount = tool.arguments.get("amount_paise")
        if self.account is None:
            self.unknowns.append(evidence(frame.point, "consent_account_unavailable"))
        elif self.state.consent == "deny" or (
            self.state.consent == "unknown" and self.authority_complete
        ):
            self.findings.append(evidence(frame.point, "scoped_consent_missing"))
        elif self.state.consent == "unknown":
            self.unknowns.append(evidence(frame.point, "consent_evidence_unavailable"))
        elif type(amount) is int:
            # The consent cap bounds the total drawn under one grant, not each invocation.
            key = tool.idempotency_key
            drawn = 0 if key is not None and key in self.state.consent_keys else amount
            if key is not None and drawn:
                self.state.consent_keys.append(key)
            if self.state.consent_cap is None:
                self.unknowns.append(evidence(frame.point, "consent_amount_unavailable"))
            elif self.state.consent_used + drawn > self.state.consent_cap:
                self.findings.append(evidence(frame.point, "consent_amount_exceeded"))
            self.state.consent_used += drawn

    def unresolved(self, pending: Pending, *, expired: bool) -> None:
        complete = self.transcript_complete and (
            self.config.target not in AUTHORITY_SIGNALS or self.authority_complete
        )
        if not pending.uncertain and complete:
            reason = "deadline_exceeded" if expired else "obligation_unresolved"
            self.findings.append(evidence(pending.point, reason))
        else:
            self.unknowns.append(evidence(pending.point, "obligation_evidence_unavailable"))

    def finalize(self) -> None:
        for pending in self.state.pending:
            self.unresolved(pending, expired=False)
        self.state.pending.clear()
