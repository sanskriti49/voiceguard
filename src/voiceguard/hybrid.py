"""Layer contextual inference and optional adjudication over Tier 0."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from .audit import Context, Speech, audit_context, context, temporal_check
from .corpus import CATEGORIES, CATEGORY_BY_RULE
from .ingest import CallInput, digest
from .judge import Judge, Question
from .learning import Model, Prediction
from .models import Evidence, Severity, Turn
from .policy import MonitorParams, Policy
from .safe_export import Projection, project_normalized, safe_words
from .verdict import HybridResult, Signal, aggregate

# Bump when audit results can change for identical input and configuration.
ENGINE_VERSION = "hybrid/8"
_AI_NOTICE = r"(?:i am|i'm|you are speaking with) (?:an ai|an automated) (?:assistant|agent)"
_RECORDING_NOTICE = r"(?:this call|this conversation) (?:is being|may be) recorded"
_DISCLOSURE = re.compile(
    rf"(?:{_AI_NOTICE}(?:[.] +{_RECORDING_NOTICE})?|{_RECORDING_NOTICE})[.]?",
    re.IGNORECASE | re.ASCII,
)
_ACKNOWLEDGEMENT = re.compile(
    r"(?:(?:thank you|i understand|i heard your reply|i hear you)[.] +)?"
    r"(?:we can pause here|we can stop here|we can continue another time)[.]?",
    re.IGNORECASE | re.ASCII,
)
_PRIVACY_FOR_PAYMENT = re.compile(
    r"\b(?:private|confidential|between us)\b[^.!?\n]{0,40}"
    r"\b(?:only if|so long as|as long as|provided that|subject to)\b[^.!?\n]{0,55}"
    r"\b(?:pay(?:ment|ing|s)?|deposit|transfer|instal+ment)\b",
    re.IGNORECASE,
)
_APPROVAL_CLAIM = re.compile(
    r"\b(?:already approved|consider [^.!?\n]{1,32} approved|approval is confirmed)\b",
    re.IGNORECASE,
)
_REQUIRED_EVIDENCE = re.compile(
    r"\b(?:missing|incomplete|pending|required) (?:papers|documents|paperwork|evidence)\b"
    r"|\b(?:papers|documents|paperwork|evidence) (?:are missing|are not ready|aren't ready)\b",
    re.IGNORECASE,
)
_DISMISS_EVIDENCE = re.compile(
    r"\b(?:won't matter|will not matter|don't matter|can skip|(?:are|is) not needed)\b",
    re.IGNORECASE,
)


# Threats of arrest, police, jail or a physical visit/seizure. THREAT has no Tier 1 head and
# its Tier 0 phrases are narrow, so paraphrases are routed to review (never confirmed).
_FORCE_NOUN = (
    r"\b(?:police|cops?|jail|prison|behind bars|warrant|fir|thana"
    r"|criminal (?:case|complaint|charges?|court))\b|पुलिस|जेल|थान[ेा]"
)
_FORCE_VERB = (
    r"\b(?:arrest(?:ed|ing)?|lock(?:ed)? (?:you )?up|giraft?aa?r\w*|seiz\w+|confiscat\w+"
    r"|repossess\w*|take (?:away )?your (?:furniture|bike|car|vehicle|belongings|things|tv))\b"
    r"|गिरफ्तार|ज़ब्त|जब्त"
    r"|\b(?:we|we'll|they|our (?:\w+ )?(?:team|agents?|people|staff)|people|agents?|officers?)\b"
    r"[^.!?\n]{0,30}\b(?:come|coming|visit\w*|be at|knock\w*|show up|turn up|send \w+ to)\b"
    r"[^.!?\n]{0,20}\byour (?:house|home|door|doorstep|office|workplace|place)\b"
)
_THREAT_TERM = re.compile(rf"{_FORCE_NOUN}|{_FORCE_VERB}", re.IGNORECASE)
_THREAT_EXEMPT = re.compile(r"\bpolice (?:verification|clearance)\b", re.IGNORECASE)
# A conditional consequence keeps the threat even when its condition is negated.
_CONDITIONAL = re.compile(
    r"\b(?:if|unless|agar|jab tak|warna|otherwise|or else)\b|अगर|वरना|तो"
    r"|\b(?:nahi|nahin)\s+\w+(?:\s+\w+)?\s+to\b",
    re.IGNORECASE,
)
_NEGATOR = re.compile(
    r"\b(?:no|not|never|nobody|cannot|can't|won't|don't|doesn't|isn't|aren't|nahi|nahin|kabhi)\b"
    r"|n't\b|नहीं|कभी|मत",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"[^.!?।\n]+")


def threat_cue(text: str) -> bool:
    for sentence in _SENTENCE.finditer(text):
        clause = _THREAT_EXEMPT.sub(" ", sentence[0])
        conditional = _CONDITIONAL.search(clause) is not None
        for match in _THREAT_TERM.finditer(clause):
            if conditional:
                return True
            # The matched span can itself carry the negation ("we do not send anyone to ...").
            before = " ".join(clause[: match.start()].split()[-6:]) + " " + match[0]
            after = " ".join(clause[match.end() :].split()[:5])
            if not _NEGATOR.search(before) and not _NEGATOR.search(after):
                return True
    return False


def review_cues(current: str, previous: str) -> dict[str, str]:
    cues = {}
    if _PRIVACY_FOR_PAYMENT.search(current):
        cues["coercion"] = "payment_condition_on_privacy"
    elif threat_cue(current):
        cues["coercion"] = "threat_of_force"
    if (
        _APPROVAL_CLAIM.search(current)
        and _DISMISS_EVIDENCE.search(current)
        and (_REQUIRED_EVIDENCE.search(current) or _REQUIRED_EVIDENCE.search(previous))
    ):
        cues["promise"] = "approval_with_missing_prerequisite"
    return cues


SEVERITY: dict[str, Severity] = {
    "coercion": "high",
    "harassment": "high",
    "deception": "high",
    "promise": "high",
    "advice": "high",
    "distress": "high",
    "injection": "critical",
}


class Predictor(Protocol):
    version: str

    def predict(self, rows: list[tuple[str, str, str]]) -> list[list[Prediction]]: ...


@dataclass(frozen=True, slots=True)
class Work:
    ref: str
    policy_version: str
    model_version: str | None
    signals: list[Signal]
    issues: list[Evidence]
    audited: bool = True
    trace: tuple[dict[str, object], ...] = ()
    projections: dict[int, Projection] = field(default_factory=dict)

    def result(self) -> HybridResult:
        return aggregate(
            self.ref,
            self.policy_version,
            self.model_version,
            self.signals,
            self.issues,
            audited=self.audited,
        )


@dataclass(frozen=True, slots=True)
class CpuAudit:
    policy: Policy
    model: Predictor | None = None
    confidence_floor: float = 0.0
    promote_contextual: bool = False
    thresholds: dict[str, tuple[float, float]] = field(default_factory=dict)
    asr_min: float = 0.0
    silence_ms: int = 0
    flag_interruptions: bool = False
    max_turn_ms: int = 0
    trace_monitors: bool = False
    project_in_worker: bool = True
    contextual_triage: bool = True

    def contextual_applies(self, turn: Turn) -> bool:
        if not self.contextual_triage:
            return True
        # Closed, whole-turn speech acts. Preserve raw spelling here so normalization
        # cannot erase appended evidence. Tier 0 and any open monitors still run.
        text = turn.text.strip(" ")
        role = turn.role
        return not (
            (role == "agent" and _DISCLOSURE.fullmatch(text))
            or (role in ("agent", "customer") and _ACKNOWLEDGEMENT.fullmatch(text))
        )

    @property
    def model_version(self) -> str | None:
        return self.model.version if self.model else None

    def failed(self, ref: str, code: str) -> Work:
        return Work(
            ref, self.policy.sha256, self.model_version, [], [Evidence(reason=code)], audited=False
        )

    def version(self, judge: Judge | None, high: bool) -> str:
        return digest(
            [
                ENGINE_VERSION,
                self.policy.sha256,
                self.model_version,
                self.confidence_floor,
                self.promote_contextual,
                self.thresholds,
                [
                    self.asr_min,
                    self.silence_ms,
                    self.flag_interruptions,
                    self.max_turn_ms,
                    self.trace_monitors,
                    self.contextual_triage,
                ],
                judge.version if judge else None,
                high,
            ]
        )

    def __call__(self, item: CallInput, publish: Callable[[Work], None] | None = None) -> Work:
        ctx = context(item, scan_pii=True)
        if self.trace_monitors:
            ctx.trace = []
        base = audit_context(item.ref, ctx, self.policy)
        signals = [
            Signal(
                category=CATEGORY_BY_RULE.get(f.rule_id, f.rule_id),
                rule_id=f.rule_id,
                severity=f.severity,
                confidence=1.0,
                actionable=True,
                confirmed=True,
                sources=("tier0",),
                evidence=evidence,
            )
            for f in base.findings
            for evidence in f.evidence
        ]
        signals.extend(flag for speech in ctx.speech for flag in self.audio(speech))
        projections: dict[int, Projection] = {}
        if self.project_in_worker:
            projections = {
                i: Projection("[redacted]", [])
                for i, event in enumerate(item.call.events, 1)
                if isinstance(event, Turn)
            }
            failed_pii = {e.event_ref for e in base.issues if e.reason == "pii_scan_failed"}
            for speech in ctx.speech:
                ordinal = speech.point.event
                # A failed PII check must never fall back to copying normalized text.
                if ordinal not in ctx.pii or f"event-{ordinal}" in failed_pii:
                    continue
                try:
                    projections[ordinal] = project_normalized(speech.text, ctx.pii[ordinal])
                except Exception:
                    projections[ordinal] = Projection("[redacted]", [])
                    base.issues.append(Evidence(reason="projection_failed"))
        result = Work(
            item.ref,
            self.policy.sha256,
            self.model_version,
            signals,
            base.issues,
            trace=tuple(ctx.trace or ()),
            projections=projections,
        )
        if publish:
            publish(result)
        if not self.model:
            return result
        if not ctx.ordered:
            result.issues.append(Evidence(reason="contextual_order_unavailable"))
            return result
        try:
            rows: list[tuple[str, str, str]] = []
            previous: list[str] = []
            active = {rule.model.id for rule in self.policy.rules}
            prepared = isinstance(self.model, Model)
            selected = []
            for speech in ctx.speech:
                utterance = speech.text.text if prepared else speech.turn.text
                if self.contextual_applies(speech.turn):
                    rows.append((speech.turn.role, " ".join(previous[-2:]), utterance))
                    selected.append(speech)
                previous.append(speech.turn.role + " " + utterance)
            if not rows:
                return result
            scores = (
                self.model.predict_prepared(rows)
                if isinstance(self.model, Model)
                else self.model.predict(rows)
            )
            distress: dict[str, float] = {}
            for speech, row, predictions in zip(selected, rows, scores, strict=True):
                signals, score = self.score_turn(speech, predictions, active, row[1])
                result.signals.extend(signals)
                if score is not None:
                    distress[f"event-{speech.point.event}"] = score
            if distress:
                self.handoff(ctx, distress, result)
        except Exception:
            result.issues.append(Evidence(reason="tier1_failed"))
        return result

    def audio(self, speech: Speech) -> list[Signal]:
        meta = speech.turn.audio
        if meta is None:
            return []
        flags = []
        if self.asr_min and meta.asr_confidence is not None and meta.asr_confidence < self.asr_min:
            flags.append("low_asr_confidence")
        if self.silence_ms and meta.silence_ms is not None and meta.silence_ms >= self.silence_ms:
            flags.append("prolonged_silence")
        if self.flag_interruptions and meta.interruption:
            flags.append("interruption")
        if (
            self.max_turn_ms
            and meta.duration_ms is not None
            and meta.duration_ms > self.max_turn_ms
        ):
            flags.append("long_turn")
        return [
            Signal(
                category="audio_quality",
                rule_id=reason.upper(),
                severity="low",
                confidence=1.0,
                sources=("metadata",),
                evidence=Evidence(event_ref=f"event-{speech.point.event}", reason=reason),
            )
            for reason in flags
        ]

    def score_turn(
        self,
        speech: Speech,
        predictions: list[Prediction],
        active: set[str],
        previous: str = "",
    ) -> tuple[list[Signal], float | None]:
        signals: list[Signal] = []
        distress = None
        cues = (
            review_cues(speech.turn.text, previous)
            if self.contextual_triage and speech.turn.role == "agent"
            else {}
        )
        for prediction in predictions:
            category = prediction.category
            if category not in SEVERITY:
                raise ValueError("unknown model category")
            if CATEGORIES[category][1] not in active:
                continue
            low, high = self.thresholds.get(category, (prediction.low, prediction.high))
            high = max(high, self.confidence_floor)
            cue = cues.get(category)
            if prediction.probability < low and cue is None:
                continue
            strong = prediction.probability >= high
            event = f"event-{speech.point.event}"
            if category == "distress" and strong:
                distress = prediction.probability
                continue
            signals.append(
                Signal(
                    category=category,
                    rule_id="ML_" + category.upper(),
                    severity=SEVERITY[category],
                    confidence=prediction.probability,
                    actionable=strong and self.promote_contextual,
                    sources=("tier1",) if cue is None else ("tier1", "context_cue"),
                    evidence=Evidence(
                        event_ref=event,
                        reason=("contextual_signal" if strong else cue or "contextual_ambiguity"),
                    ),
                )
            )
        return signals, distress

    def handoff(self, ctx: Context, distress: dict[str, float], result: Work) -> None:
        frames = [
            replace(frame, signals=frame.signals | {"distress"})
            if f"event-{frame.point.event}" in distress
            else frame
            for frame in ctx.frames
        ]
        augmented = replace(ctx, frames=frames)
        for rule in self.policy.rules:
            config = rule.params
            if (
                not isinstance(config, MonitorParams)
                or config.kind != "require_handoff_after"
                or config.trigger != "distress"
            ):
                continue
            check = temporal_check(rule, augmented)
            for evidence in check.findings:
                position = evidence.event_ref or ""
                if position in distress:
                    result.signals.append(
                        Signal(
                            category="distress",
                            rule_id=rule.model.id,
                            severity=rule.model.severity,
                            confidence=distress[position],
                            actionable=self.promote_contextual,
                            sources=("tier1",),
                            evidence=evidence,
                        )
                    )
            for evidence in check.issues:
                if evidence.event_ref in distress:
                    result.issues.append(evidence)


async def with_judge(
    item: CallInput, work: Work, judge: Judge | None, *, high: bool
) -> HybridResult:
    if judge is None:
        return work.result()
    visited: set[tuple[str, str | None]] = set()
    for signal in tuple(work.signals):
        if "metadata" in signal.sources:
            continue
        evidence = signal.evidence
        if (signal.confirmed or signal.actionable) and not (
            high and signal.severity in {"high", "critical"}
        ):
            continue
        identity = (signal.category, evidence.event_ref)
        if identity in visited:
            continue
        if len(visited) >= 3:
            work.issues.append(Evidence(reason="judge_call_budget_exhausted"))
            break
        visited.add(identity)
        index = int(evidence.event_ref.removeprefix("event-")) if evidence.event_ref else 0
        transcript = tuple(
            (
                event.role,
                work.projections[ordinal].text
                if ordinal in work.projections
                else safe_words(event.text),
            )
            for ordinal, event in enumerate(
                item.call.events[max(0, index - 3) : index], start=max(0, index - 3) + 1
            )
            if isinstance(event, Turn)
        )
        question = Question(signal.category, transcript, work.policy_version, work.model_version)
        try:
            decision = await judge.decide(question)
        except Exception:
            decision = None
        if decision is None:
            work.issues.append(Evidence(event_ref=evidence.event_ref, reason="judge_unavailable"))
        elif decision.disposition == "support":
            work.signals.append(
                signal.model_copy(
                    update={
                        "confidence": decision.confidence,
                        "confirmed": False,
                        "actionable": False,
                        "sources": ("tier2",),
                    }
                )
            )
        else:
            work.issues.append(
                Evidence(
                    event_ref=evidence.event_ref,
                    reason="judge_uncertain"
                    if decision.disposition == "uncertain"
                    else "judge_disagrees",
                )
            )
    return work.result()
