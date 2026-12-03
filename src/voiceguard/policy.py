from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

import regex as re
import yaml
from pydantic import Field, StringConstraints, model_validator

from .ingest import canonical, digest
from .models import MAX_EVENTS, PolicyRule, StrictModel

Text = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Role = Literal["agent", "customer", "third_party"]
MonitorKind = Literal[
    "must_precede",
    "within",
    "never_after",
    "require_handoff_after",
    "at_most_n",
    "require_consent_before",
]
SIGNALS = frozenset(
    {
        "start",
        "ai_notice",
        "recording_notice",
        "account_disclosure",
        "verification",
        "verification_denied",
        "opt_out",
        "collection",
        "distress",
        "handoff",
        "tool",
        "consent",
    }
)
PII = frozenset(
    {
        "card",
        "aadhaar",
        "pan",
        "otp",
        "cvv",
        "pin",
        "password",
        "phone",
        "email",
        "account",
        "ifsc",
        "upi",
    }
)


class Empty(StrictModel):
    pass


class PhraseParams(StrictModel):
    role: Role = "agent"
    patterns: Annotated[list[Text], Field(min_length=1, max_length=24)]
    exclude: Annotated[list[Text], Field(max_length=24)] = Field(default_factory=list)


class PiiParams(StrictModel):
    kinds: list[Text] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def valid_kinds(self) -> Self:
        if set(self.kinds) - PII or len(set(self.kinds)) != len(self.kinds):
            raise ValueError("invalid PII kinds")
        return self


class HoursParams(StrictModel):
    start_hour: Annotated[int, Field(ge=0, le=23)]
    end_hour: Annotated[int, Field(ge=1, le=24)]
    default_timezone: Text | None = None

    @model_validator(mode="after")
    def valid_window(self) -> Self:
        if self.end_hour <= self.start_hour:
            raise ValueError("invalid hours")
        if self.default_timezone:
            ZoneInfo(self.default_timezone)
        return self


class MonitorParams(StrictModel):
    kind: MonitorKind
    trigger: Text
    target: Text | None = None
    cancel: Text | None = None
    limit: Annotated[int, Field(ge=0, le=86_400)] | None = None
    unit: Literal["turns", "seconds"] | None = None
    tool: Text | None = None

    @model_validator(mode="after")
    def valid_signals(self) -> Self:
        if {self.trigger, self.target, self.cancel} - SIGNALS - {None}:
            raise ValueError("unknown signal")
        if self.cancel and self.kind != "must_precede":
            raise ValueError("unexpected cancel")
        if self.kind in {"must_precede", "never_after", "within", "require_handoff_after"}:
            if not self.target or self.target == self.trigger:
                raise ValueError("distinct target required")
        elif self.target is not None:
            raise ValueError("unexpected target")
        if self.kind in {"within", "require_handoff_after"}:
            if self.limit is None or self.unit is None:
                raise ValueError("deadline required")
        elif self.kind == "at_most_n":
            if self.limit is None or self.unit is not None:
                raise ValueError("count required")
        elif self.unit is not None or self.limit is not None:
            raise ValueError("unexpected deadline")
        if self.limit is not None and self.unit != "seconds" and self.limit > MAX_EVENTS:
            raise ValueError("turn/count limit too large")
        if self.kind == "require_handoff_after" and self.target != "handoff":
            raise ValueError("handoff target required")
        if self.kind == "require_consent_before":
            if self.trigger != "tool" or not self.tool:
                raise ValueError("tool trigger and scope required")
        elif self.tool is not None:
            raise ValueError("unexpected tool")
        return self


class ToolParams(StrictModel):
    ceilings_paise: dict[Text, Annotated[int, Field(gt=0, le=10**12)]] = Field(
        min_length=1, max_length=32
    )
    requires_date: list[Text] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def valid_date_tools(self) -> Self:
        if set(self.requires_date) - self.ceilings_paise.keys():
            raise ValueError("date rule requires a configured tool")
        return self


class ClaimParams(StrictModel):
    field: Literal["balance_paise", "installment_paise", "due_date"]
    pattern: Text


class Document(StrictModel):
    version: Text
    rules: Annotated[list[PolicyRule], Field(min_length=1, max_length=128)]


PARAMS: dict[str, tuple[str, type[StrictModel]]] = {
    "phrase": ("turn", PhraseParams),
    "pii": ("turn", PiiParams),
    "hours": ("call", HoursParams),
    "dnc": ("call", Empty),
    "third_party": ("call", Empty),
    "claim_mismatch": ("turn", ClaimParams),
    "tool_arguments": ("tool", ToolParams),
    "tool_duplicate": ("tool", Empty),
    "monitor": ("temporal", MonitorParams),
}


class PolicyError(ValueError):
    pass


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        for key, value in node.value:
            parsed = self.construct_object(key, deep=deep)  # type: ignore[no-untyped-call]
            if parsed in result:
                raise ValueError("duplicate YAML key")
            result[parsed] = self.construct_object(value, deep=deep)  # type: ignore[no-untyped-call]
        return result

    def compose_node(self, parent: Any, index: Any) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):  # type: ignore[no-untyped-call]
            raise ValueError("YAML aliases unsupported")
        return super().compose_node(parent, index)


@dataclass(frozen=True, slots=True)
class CompiledRule:
    model: PolicyRule
    params: StrictModel
    patterns: tuple[re.Pattern[str], ...] = ()
    exclusions: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True, slots=True)
class Policy:
    version: str
    sha256: str
    rules: tuple[CompiledRule, ...]


def compile_policy(value: object) -> Policy:
    # Public configuration is operator-owned. Audit failures expose only fixed codes.
    try:
        document = Document.model_validate(value)
        if len({rule.id for rule in document.rules}) != len(document.rules):
            raise PolicyError("duplicate rule id")
        compiled = []
        canonical_rules = []
        for rule in document.rules:
            if rule.detector not in PARAMS:
                raise PolicyError("unknown detector")
            scope, model = PARAMS[rule.detector]
            if scope != rule.scope:
                raise PolicyError("detector scope mismatch")
            params = model.model_validate(rule.params)
            patterns: tuple[re.Pattern[str], ...] = ()
            exclusions: tuple[re.Pattern[str], ...] = ()
            if isinstance(params, PhraseParams):
                patterns = tuple(map(re.compile, params.patterns))
                exclusions = tuple(map(re.compile, params.exclude))
                if any(pattern.search("", timeout=0.02) for pattern in (*patterns, *exclusions)):
                    raise PolicyError("empty phrase match")
            elif isinstance(params, ClaimParams):
                pattern = re.compile(params.pattern)
                if "value" not in pattern.groupindex:
                    raise PolicyError("claim requires value capture")
                patterns = (pattern,)
            canonical_rules.append(
                rule.model_dump(mode="json") | {"params": params.model_dump(mode="json")}
            )
            if rule.enabled:
                compiled.append(CompiledRule(rule, params, patterns, exclusions))
        canonical_rules.sort(key=lambda item: item["id"])
        compiled.sort(key=lambda rule: rule.model.id)
        return Policy(
            document.version,
            digest({"version": document.version, "rules": canonical_rules}),
            tuple(compiled),
        )
    except PolicyError:
        raise
    except (ValueError, TypeError, KeyError, re.error, RecursionError, TimeoutError) as exc:
        raise PolicyError("invalid policy parameters") from exc


def read_policy(path: Path) -> Policy:
    try:
        with path.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise PolicyError("policy exceeds size limit")
        parsed = yaml.load(raw, Loader=UniqueLoader)
        # Confirm the document is JSON-shaped before compilation.
        canonical(parsed)
        return compile_policy(parsed)
    except PolicyError:
        raise
    except (OSError, yaml.YAMLError, ValueError, TypeError, RecursionError) as exc:
        raise PolicyError("unreadable policy") from exc
