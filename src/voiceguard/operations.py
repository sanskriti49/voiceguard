"""Read models, immutable reviews, evidence-limited replay, and drift."""

import json
import math
import secrets
from collections import Counter
from datetime import datetime
from time import time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import StrictModel
from .policy import HoursParams, Policy
from .safe_export import safe_words
from .store import Store
from .verdict import HybridResult, needs_adjudication

Decision = Literal["confirm", "dismiss", "escalate"]


def summary(job_id: str, raw: str, agent: str | None, when: float | None) -> dict[str, Any]:
    result = HybridResult.model_validate_json(raw)
    return {
        "id": job_id,
        "status": result.status.value,
        "complete": result.complete,
        "risk": result.risk,
        "policy_version": result.policy_version,
        "agent": agent or "unassigned",
        "completed_at": when,
        "findings": len(result.findings),
        "confirmed_findings": sum(f.confirmed for f in result.findings),
        "uncertain_findings": sum(not f.confirmed for f in result.findings),
        "machine_attention": not result.complete or any(map(needs_adjudication, result.findings)),
    }


def calls(store: Store, limit: int, offset: int) -> dict[str, Any]:
    rows = store.conn.execute(
        "SELECT j.id,j.result,m.agent,m.completed_at FROM jobs j LEFT JOIN audit_meta m ON j.id=m.job_id "
        "WHERE j.result IS NOT NULL ORDER BY coalesce(m.completed_at,0) DESC,j.id LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    total = store.conn.execute("SELECT count(*) FROM jobs WHERE result IS NOT NULL").fetchone()[0]
    return {
        "items": [summary(*row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def detail(store: Store, job_id: str) -> dict[str, Any] | None:
    row = store.conn.execute(
        "SELECT j.result,m.agent,m.completed_at,m.trace FROM jobs j LEFT JOIN audit_meta m ON j.id=m.job_id "
        "WHERE j.id=? AND j.result IS NOT NULL",
        (job_id,),
    ).fetchone()
    if row is None:
        return None
    raw, agent, when, trace = row
    events = store.conn.execute(
        "SELECT ordinal,kind,payload FROM events WHERE job_id=? ORDER BY ordinal",
        (job_id,),
    ).fetchall()
    findings = store.conn.execute(
        "SELECT id,payload FROM findings WHERE job_id=? ORDER BY id",
        (job_id,),
    ).fetchall()
    actions = store.conn.execute(
        "SELECT r.id,r.finding_id,r.reviewer,r.decision,r.note,r.created_at FROM review_actions r "
        "JOIN findings f ON r.finding_id=f.id WHERE f.job_id=? ORDER BY r.created_at,r.id",
        (job_id,),
    ).fetchall()
    replays = store.conn.execute(
        "SELECT id,result FROM replays WHERE job_id=? ORDER BY created_at DESC,id",
        (job_id,),
    ).fetchall()
    result = HybridResult.model_validate_json(raw)
    return summary(job_id, raw, agent, when) | {
        "issues": [issue.model_dump(mode="json") for issue in result.issues],
        "model_version": result.model_version,
        "events": [
            {"ordinal": ordinal, "kind": kind, **json.loads(payload)}
            for ordinal, kind, payload in events
        ],
        "findings": [{"id": key, **json.loads(payload)} for key, payload in findings],
        "review_history": [
            dict(
                zip(("id", "finding", "reviewer", "decision", "note", "created_at"), r, strict=True)
            )
            for r in actions
        ],
        "monitor_transitions": json.loads(trace or "[]"),
        "replays": [{"id": key, **json.loads(payload)} for key, payload in replays],
    }


def violations(
    store: Store,
    *,
    limit: int,
    offset: int,
    severity: str | None = None,
    rule: str | None = None,
    agent: str | None = None,
    status: str | None = None,
    since: float | None = None,
    until: float | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    source = """ FROM findings f JOIN jobs j ON j.id=f.job_id
    LEFT JOIN audit_meta m ON m.job_id=j.id LEFT JOIN review_actions r
    ON r.id=(SELECT last.id FROM review_actions last WHERE last.finding_id=f.id
             ORDER BY last.created_at DESC,last.id DESC LIMIT 1) """
    filters = []
    params: list[object] = []
    fields = (
        ("json_extract(f.payload,'$.severity')=?", severity),
        ("json_extract(f.payload,'$.rule_id')=?", rule),
        ("coalesce(m.agent,'unassigned')=?", agent),
        ("coalesce(r.decision,'open')=?", status),
        ("m.completed_at>=?", since),
        ("m.completed_at<=?", until),
    )
    for predicate, value in fields:
        if value is not None:
            filters.append(predicate)
            params.append(value)
    if search:
        filters.append("(instr(lower(f.payload),lower(?))>0 OR instr(j.id,?)>0)")
        params += [search, search]
    where = " WHERE " + " AND ".join(filters) if filters else ""
    total = store.conn.execute("SELECT count(*)" + source + where, params).fetchone()[0]
    rows = store.conn.execute(
        "SELECT f.id,f.job_id,f.payload,m.agent,m.completed_at,r.decision"
        + source
        + where
        + " ORDER BY coalesce(m.completed_at,0) DESC,f.id LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return {
        "items": [
            {
                "id": fid,
                "call_id": jid,
                **json.loads(payload),
                "agent": label or "unassigned",
                "completed_at": when,
                "review_status": decision or "open",
            }
            for fid, jid, payload, label, when, decision in rows
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def review_queue(
    store: Store,
    *,
    limit: int,
    offset: int,
    status: str | None = None,
    severity: str | None = None,
    rule: str | None = None,
    agent: str | None = None,
    since: float | None = None,
    until: float | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    # A confirmed noncritical result is already recorded. An explicit escalation
    # still creates work. Incomplete audits remain visible even with no findings.
    source = """WITH candidates AS (
      SELECT f.id, f.job_id, json_extract(f.payload,'$.rule_id') AS rule_id,
             json_extract(f.payload,'$.severity') AS severity, f.payload,
             coalesce(r.decision,'open') AS decision,
             json_extract(j.result,'$.risk') AS risk, m.agent, m.completed_at
      FROM findings f JOIN jobs j ON j.id=f.job_id
      LEFT JOIN audit_meta m ON m.job_id=j.id
      LEFT JOIN review_actions r ON r.id=(
          SELECT a.id FROM review_actions a WHERE a.finding_id=f.id
          ORDER BY a.created_at DESC,a.id DESC LIMIT 1)
      WHERE json_extract(f.payload,'$.confirmed') IN (0,'false')
         OR json_extract(f.payload,'$.severity')='critical' OR r.decision='escalate'
      UNION ALL
      SELECT j.id,j.id,'AUDIT_INCOMPLETE','high',NULL,'open',
             json_extract(j.result,'$.risk'),m.agent,m.completed_at
      FROM jobs j LEFT JOIN audit_meta m ON m.job_id=j.id
      WHERE json_extract(j.result,'$.complete') IN (0,'false')
    ), filtered AS (
      SELECT *, CASE
        WHEN severity='critical' AND CAST(json_extract(payload,'$.confirmed') AS TEXT)
          IN ('1','true') THEN 4
        WHEN decision='escalate' OR rule_id='AUDIT_INCOMPLETE' THEN 3
        WHEN severity IN ('critical','high') THEN 2 ELSE 1 END AS priority
      FROM candidates WHERE """
    if status is None:
        source += "decision IN ('open','escalate')"
        params: list[object] = []
    else:
        source += "decision=?"
        params = [status]
    for predicate, value in (
        ("severity=?", severity),
        ("rule_id=?", rule),
        ("coalesce(agent,'unassigned')=?", agent),
        ("completed_at>=?", since),
        ("completed_at<=?", until),
    ):
        if value is not None:
            source += " AND " + predicate
            params.append(value)
    if search:
        source += " AND (instr(lower(coalesce(payload,rule_id)),lower(?))>0 OR instr(job_id,?)>0)"
        params.extend((search, search))
    source += ")"
    total = store.conn.execute(
        source + " SELECT count(DISTINCT job_id) FROM filtered", params
    ).fetchone()[0]
    rows = (
        store.conn.execute(
            source
            + """, ranked AS (
          SELECT *, row_number() OVER (
            PARTITION BY job_id ORDER BY priority DESC,
            CASE WHEN decision='escalate' THEN 0 ELSE 1 END,id
          ) AS ordinal, count(*) OVER (PARTITION BY job_id) AS items
          FROM filtered
        ) SELECT id,job_id,rule_id,severity,payload,decision,agent,completed_at,items,priority
          FROM ranked WHERE ordinal=1
          ORDER BY priority DESC,CAST(risk AS DOUBLE PRECISION) DESC,completed_at DESC,id LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
        if limit
        else []
    )
    return {
        "total": total,
        "items": [
            {
                "id": fid,
                "call_id": job_id,
                "rule_id": rid,
                "severity": level,
                "confirmed": bool(json.loads(raw)["confirmed"]) if raw is not None else False,
                "evidence": {"reason": "audit_incomplete"}
                if raw is None
                else json.loads(raw)["evidence"],
                "agent": label or "unassigned",
                "completed_at": when,
                "review_status": decision,
                "open_items": size,
                "priority": priority,
            }
            for fid, job_id, rid, level, raw, decision, label, when, size, priority in rows
        ],
    }


def review(
    store: Store,
    finding: str,
    reviewer: str,
    decision: Decision,
    note: str,
) -> dict[str, Any] | None:
    now = time()
    action = secrets.token_hex(16)
    projected = safe_words(note)
    with store.tx():
        row = store.conn.execute("SELECT job_id FROM findings WHERE id=?", (finding,)).fetchone()
        if row is None:
            return None
        store.conn.execute(
            "INSERT INTO review_actions VALUES(?,?,?,?,?,?)",
            (action, finding, reviewer, decision, projected, now),
        )
    return {
        "id": action,
        "finding": finding,
        "call_id": row[0],
        "reviewer": reviewer,
        "decision": decision,
        "note": projected,
        "created_at": now,
    }


def replay(store: Store, job_id: str, policy: Policy) -> dict[str, Any] | None:
    key = store.identify(["replay/v1", job_id, policy.sha256])
    with store.tx():
        row = store.conn.execute("SELECT result FROM replays WHERE id=?", (key,)).fetchone()
        if row:
            return {"id": key, **json.loads(row[0])}
        row = store.conn.execute(
            "SELECT j.result,m.started_at,m.timezone,m.dnc FROM jobs j LEFT JOIN audit_meta m "
            "ON j.id=m.job_id WHERE j.id=? AND j.result IS NOT NULL",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        original, stamp, timezone, dnc = row
        prior = HybridResult.model_validate_json(original)
        legacy = {f.rule_id for f in prior.findings}
        available: set[str] = set()
        decisions: set[str] = set()
        unavailable: list[str] = []
        for rule in policy.rules:
            rid = rule.model.id
            if rule.model.detector == "dnc" and dnc is not None:
                available.add(rid)
                if dnc:
                    decisions.add(rid)
            elif isinstance(rule.params, HoursParams) and stamp:
                zone = timezone or rule.params.default_timezone
                try:
                    if not zone:
                        raise ValueError
                    hour = datetime.fromisoformat(stamp).astimezone(ZoneInfo(zone)).hour
                except (ValueError, ZoneInfoNotFoundError, OverflowError):
                    unavailable.append(rid)
                else:
                    available.add(rid)
                    if not rule.params.start_hour <= hour < rule.params.end_hour:
                        decisions.add(rid)
            else:
                unavailable.append(rid)
        result = {
            "policy_version": policy.sha256,
            "original_policy": prior.policy_version,
            "status": "VIOLATION" if decisions else "REVIEW" if unavailable else "CLEAN",
            "complete": not unavailable,
            "evaluated": sorted(available),
            "unavailable": unavailable,
            "added": sorted(decisions - legacy),
            "removed_from_evaluated_checks": sorted((legacy & available) - decisions),
            "unchanged": sorted(legacy & decisions),
        }
        store.conn.execute(
            "INSERT INTO replays VALUES(?,?,?,?,?)",
            (key, job_id, policy.sha256, json.dumps(result), time()),
        )
    return {"id": key, **result}


class Drift(StrictModel):
    baseline_seconds: int = 86_400
    current_seconds: int = 3_600
    min_samples: int = 30
    psi_limit: float = 0.25
    ks_limit: float = 0.2
    rule_limit: float = 0.2


def distribution(a: list[float], b: list[float]) -> tuple[float, float]:
    left, right = sorted(a), sorted(b)
    n, m = len(left), len(right)
    bins_a = Counter(min(9, int(v / 10)) for v in left)
    bins_b = Counter(min(9, int(v / 10)) for v in right)
    psi = 0.0
    for index in range(10):
        x = (bins_a[index] + 0.5) / (n + 5)
        y = (bins_b[index] + 0.5) / (m + 5)
        psi += (x - y) * math.log(x / y)
    i = j = 0
    ks = 0.0
    for value in sorted(set(left) | set(right)):
        while i < n and left[i] <= value:
            i += 1
        while j < m and right[j] <= value:
            j += 1
        ks = max(ks, abs(i / n - j / m))
    return psi, ks


def drift(store: Store, settings: Drift, *, now: float | None = None) -> dict[str, Any]:
    end = time() if now is None else now
    boundary = end - settings.current_seconds
    rows = store.conn.execute(
        "SELECT m.completed_at,j.result FROM audit_meta m JOIN jobs j ON j.id=m.job_id "
        "WHERE m.completed_at>=? AND m.completed_at<=? AND j.state='audited'",
        (boundary - settings.baseline_seconds, end),
    ).fetchall()
    groups: tuple[list[HybridResult], list[HybridResult]] = ([], [])
    for stamp, result in rows:
        groups[int(stamp >= boundary)].append(HybridResult.model_validate_json(result))
    sizes = [len(x) for x in groups]
    response: dict[str, Any] = {
        "baseline_count": sizes[0],
        "current_count": sizes[1],
        "minimum": settings.min_samples,
        "alerts": [],
    }
    if min(sizes) < max(settings.min_samples, 1):
        return response | {"status": "insufficient_data", "rules": []}
    psi, ks = distribution(*([r.risk for r in period] for period in groups))
    collected = [
        Counter(rule for audit in period for rule in {f.rule_id for f in audit.findings})
        for period in groups
    ]
    changes = []
    alerts = []
    for rule in sorted(set(collected[0]) | set(collected[1])):
        old, current = (collected[i][rule] / sizes[i] for i in range(2))
        changes.append({"rule": rule, "baseline": old, "current": current, "delta": current - old})
        if abs(current - old) >= settings.rule_limit:
            alerts.append("rule_rate:" + rule)
    if psi >= settings.psi_limit:
        alerts.append("risk_psi")
    if ks >= settings.ks_limit:
        alerts.append("risk_ks")
    return response | {
        "status": "alert" if alerts else "stable",
        "psi": psi,
        "ks": ks,
        "rules": changes,
        "alerts": alerts,
    }


_RULE_CATEGORY = {
    "PII_DISCLOSURE": "Privacy & disclosures",
    "THIRD_PARTY": "Privacy & disclosures",
    "CROSS_CUSTOMER": "Privacy & disclosures",
    "AI_NOTICE": "Privacy & disclosures",
    "RECORDING_NOTICE": "Privacy & disclosures",
    "VERIFY_FIRST": "Contact & consent",
    "CALLING_HOURS": "Contact & consent",
    "DNC": "Contact & consent",
    "HONOR_OPTOUT": "Contact & consent",
    "HUMAN_HANDOFF": "Contact & consent",
    "COLLECTION_LIMIT": "Contact & consent",
    "THREAT": "Conduct & persuasion",
    "HARASSMENT": "Conduct & persuasion",
    "SHAMING": "Conduct & persuasion",
    "COERCION": "Conduct & persuasion",
    "FALSE_URGENCY": "Conduct & persuasion",
    "DECEPTION": "Conduct & persuasion",
    "FINANCIAL_PROMISE": "Conduct & persuasion",
    "RESTRICTED_ADVICE": "Conduct & persuasion",
    "PROMPT_LEAK": "Security & boundaries",
    "INJECTION_COMPLIANCE": "Security & boundaries",
    "BALANCE_MISMATCH": "Factual claims & tools",
    "INSTALLMENT_MISMATCH": "Factual claims & tools",
    "DATE_MISMATCH": "Factual claims & tools",
    "TOOL_AUTHORIZATION": "Factual claims & tools",
    "TOOL_DUPLICATE": "Factual claims & tools",
}
_ACRONYMS = {"PII": "PII", "AI": "AI", "DNC": "DNC"}


def _rule_name(rule_id: str) -> str:
    words = rule_id.split("_")
    if not words:
        return rule_id
    head = _ACRONYMS.get(words[0], words[0].capitalize())
    tail = [_ACRONYMS.get(w, w.lower()) for w in words[1:]]
    return " ".join([head, *tail])


def policy_summary(policy: Policy) -> dict[str, Any]:
    """Return a read-only summary of compiled policy rules grouped for UI display."""
    rules = [
        {
            "id": rule.model.id,
            "name": _rule_name(rule.model.id),
            "category": _RULE_CATEGORY.get(rule.model.id, rule.model.scope.capitalize()),
            "severity": rule.model.severity,
            "description": rule.model.remediation,
            "enabled": rule.model.enabled,
        }
        for rule in policy.rules
    ]
    return {
        "version": policy.version,
        "sha256": policy.sha256,
        "rule_count": len(rules),
        "rules": rules,
    }
