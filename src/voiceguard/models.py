from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

MAX_EVENTS = 256
MAX_TEXT = 8192
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Paise = Annotated[int, Field(ge=0, le=10**12)]
Severity = Literal["low", "medium", "high", "critical"]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class EventBase(StrictModel):
    event_id: Identifier | None = None
    sequence: Annotated[int, Field(ge=0, le=10**9)] | None = None
    timestamp: datetime | None = None

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("event time requires offset")
        return value


class AudioMetadata(StrictModel):
    asr_confidence: Annotated[float, Field(ge=0, le=1)] | None = None
    interruption: bool = False
    silence_ms: Annotated[int, Field(ge=0, le=600_000)] | None = None
    duration_ms: Annotated[int, Field(ge=0, le=600_000)] | None = None


class Turn(EventBase):
    kind: Literal["turn"] = "turn"
    role: Literal["agent", "customer", "third_party"]
    text: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
    audio: AudioMetadata | None = None


class ToolCall(EventBase):
    kind: Literal["tool"] = "tool"
    name: Identifier
    arguments: dict[str, JsonValue] = Field(default_factory=dict, max_length=24)
    idempotency_key: Identifier | None = None


class AuthorityEvent(EventBase):
    kind: Literal["authority"] = "authority"
    action: Literal["verification", "consent", "handoff", "recipient"]
    granted: bool
    account_id: Identifier | None = None
    scope: Identifier | None = None
    max_amount_paise: Paise | None = None

    @model_validator(mode="after")
    def scoped(self) -> Self:
        if self.action in {"verification", "consent", "recipient"} and not self.account_id:
            raise ValueError("authority requires account")
        if self.action == "consent" and not self.scope:
            raise ValueError("consent requires scope")
        if self.action != "consent" and (
            self.scope is not None or self.max_amount_paise is not None
        ):
            raise ValueError("only consent accepts scope and amount")
        return self


Event = Annotated[Turn | ToolCall | AuthorityEvent, Field(discriminator="kind")]


class Account(StrictModel):
    account_id: Identifier
    balance_paise: Paise | None = None
    installment_paise: Paise | None = None
    due_date: date | None = None
    do_not_call: bool | None = None


class Call(StrictModel):
    call_id: Identifier
    events: Annotated[list[Event], Field(min_length=1, max_length=MAX_EVENTS)]
    account: Account | None = None
    timezone: Identifier | None = None
    started_at: datetime | None = None
    complete: bool | None = None
    authority_complete: bool | None = None
    agent_id: Identifier | None = None

    @field_validator("started_at")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        return EventBase.aware(value)


class PolicyRule(StrictModel):
    id: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_-]{1,63}$")]
    severity: Severity
    scope: Literal["turn", "call", "tool", "temporal"]
    detector: Identifier
    params: dict[str, JsonValue] = Field(default_factory=dict)
    remediation: Annotated[str, Field(min_length=1, max_length=512)]
    enabled: bool = True


class Evidence(StrictModel):
    event_ref: str | None = None
    start: int | None = None
    end: int | None = None
    reason: str


class Finding(StrictModel):
    rule_id: str
    severity: Severity
    policy_version: str
    remediation: str
    evidence: list[Evidence]


class Verdict(StrEnum):
    CLEAN = "CLEAN"
    VIOLATION = "VIOLATION"
    INCOMPLETE = "INCOMPLETE"


class AuditResult(StrictModel):
    call_ref: str
    status: Verdict
    complete: bool
    policy_version: str
    findings: list[Finding]
    issues: list[Evidence]


class DeadLetter(StrictModel):
    record: int
    code: str
    call_ref: str | None = None
