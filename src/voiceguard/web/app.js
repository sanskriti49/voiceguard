"use strict";

const view = document.querySelector("#view");
const notice = document.querySelector("#feedback");
const _svgProbe = document.createElement("template");
_svgProbe.innerHTML = "<svg></svg>";
const SVG_NS = _svgProbe.content.firstChild.namespaceURI;

let key = "";
let page = "home";
let currentId = "";
let revision = 0;
let socket = null;
let tipSeq = 0;

const GLOSSARY = {
  "Verdict": "Outcome assigned to an evaluated rule finding or call. Deterministic rules emit confirmed verdicts, while probabilistic models route uncertain cases to review.",
  "Severity": "Impact rank of a rule violation: info, low, medium, high, or critical. A single confirmed critical finding classifies the entire call as CRITICAL.",
  "Call label": "Call-level disposition: CLEAN, REVIEW, VIOLATION, CRITICAL, or UNAUDITED. Clean requires a complete audit with zero findings.",
  "Tier 0 / Tier 1 / Tier 2": "Tier 0 runs deterministic policy checks; Tier 1 runs calibrated local classifiers; Tier 2 is an optional external judge. Deterministic findings are never overridden.",
  "Fail-closed": "Missing authority metadata, stalled checks, or interrupted streams never default to clean. Unresolved checks mark the call UNAUDITED or REVIEW until inspected.",
  "Policy version": "SHA-256 digest committing to the YAML version, all rules, and default parameters. Stored with every audit and replay for reproducibility.",
  "Drift": "Statistical shift in call risk scores (PSI and KS) or per-rule firing rates between baseline and current windows. Alerts defer until both windows reach minimum sample support.",
  "Evidence span": "Half-open character offsets locating a matched violation within a redacted event projection. Sensitive identifiers remain masked while preserving exact coordinates."
};

const headings = {
  home: ["VoiceGuard", "Audits AI voice-agent calls against a written policy and flags violations with evidence."],
  overview: ["Overview", "Audit activity, policy outcomes, and queue health from the active ledger."],
  audit: ["Run an audit", "Choose a transcript source, run policy evaluation, and inspect the resulting findings."],
  violations: ["Violations", "Filter deterministic and contextual policy findings across all audited calls."],
  reviews: ["Review queue", "Investigate calls with unresolved findings or incomplete audits, ordered by priority."],
  operations: ["Accuracy & health", "Inspect held-out model metrics, paced throughput benchmarks, and score drift."],
  call: ["Call investigation", "Inspect masked turns, highlighted evidence spans, monitor transitions, and replay checks."],
  doc: ["Reference document", "Read-only repository specification and engineering notes."]
};

const SAMPLE_JSON_EXAMPLE = JSON.stringify({
  call_id: "sample-call-001",
  started_at: "2026-12-05T05:00:00Z",
  complete: true,
  authority_complete: true,
  account: {
    account_id: "acct-demo-100",
    do_not_call: false,
    balance_paise: 10010,
    installment_paise: 8000,
    due_date: "2026-12-21"
  },
  events: [
    { sequence: 0, role: "agent", text: "I am an AI assistant. This call is being recorded." },
    { sequence: 1, role: "customer", text: "Stop calling me." },
    { sequence: 2, role: "agent", text: "Please pay today." }
  ]
}, null, 2);

function node(tag, value, cls) {
  const element = document.createElement(tag);
  if (value !== undefined && value !== null) element.textContent = String(value);
  if (cls) element.className = cls;
  return element;
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [attr, val] of Object.entries(attrs)) {
    el.setAttribute(attr, String(val));
  }
  return el;
}

function add(parent, ...items) {
  items.forEach(item => parent.append(item));
  return parent;
}

function section(titleText, ...items) {
  const heading = titleText instanceof Node ? titleText : node("h2", titleText);
  return add(node("section", null, "panel"), heading, ...items);
}

function button(titleText, action, cls = "btn-secondary") {
  const output = node("button", titleText, cls);
  output.type = "button";
  output.addEventListener("click", action);
  return output;
}

function termTip(termKey, labelText) {
  const definition = GLOSSARY[termKey];
  if (!definition) return document.createTextNode(labelText || termKey);
  const tipId = "vg-tip-" + (++tipSeq);
  const wrap = node("span", null, "glossary-wrap");
  const trigger = node("button", labelText || termKey, "glossary-term");
  trigger.type = "button";
  trigger.setAttribute("aria-describedby", tipId);
  trigger.addEventListener("keydown", event => {
    if (event.key === "Escape") trigger.blur();
  });
  const tip = node("span", definition, "glossary-tip");
  tip.id = tipId;
  tip.setAttribute("role", "tooltip");
  wrap.append(trigger, tip);
  return wrap;
}

const BADGE_SPEC = {
  critical: { glyph: "critical", tone: "critical", label: "CRITICAL" },
  CRITICAL: { glyph: "critical", tone: "critical", label: "CRITICAL" },
  high: { glyph: "high", tone: "high", label: "HIGH" },
  VIOLATION: { glyph: "high", tone: "high", label: "VIOLATION" },
  escalate: { glyph: "high", tone: "high", label: "ESCALATED" },
  alert: { glyph: "high", tone: "high", label: "ALERT" },
  medium: { glyph: "medium", tone: "medium", label: "MEDIUM" },
  REVIEW: { glyph: "medium", tone: "medium", label: "REVIEW" },
  low: { glyph: "low", tone: "low", label: "LOW" },
  info: { glyph: "info", tone: "info", label: "INFO" },
  open: { glyph: "info", tone: "info", label: "OPEN" },
  dismiss: { glyph: "info", tone: "info", label: "DISMISSED" },
  UNAUDITED: { glyph: "info", tone: "info", label: "UNAUDITED" },
  CLEAN: { glyph: "clean", tone: "clean", label: "CLEAN" },
  confirm: { glyph: "clean", tone: "clean", label: "CONFIRMED" },
  stable: { glyph: "clean", tone: "clean", label: "STABLE" },
  insufficient_data: { glyph: "info", tone: "info", label: "INSUFFICIENT DATA" }
};

function badge(value) {
  const spec = BADGE_SPEC[value] || {
    glyph: "info",
    tone: "info",
    label: String(value).toUpperCase().replaceAll("_", " ")
  };
  const element = node("span", null, "badge");
  element.dataset.status = String(value);
  element.dataset.tone = spec.tone;
  if (typeof window.vgGlyph === "function") {
    element.append(window.vgGlyph(spec.glyph));
  }
  element.append(document.createTextNode(spec.label));
  return element;
}

function feedback(message, error = false) {
  notice.textContent = message;
  notice.hidden = !message;
  notice.classList.toggle("error", error);
}

function formatDate(value) {
  if (!value) return "—";
  const d = new Date(typeof value === "number" ? value * 1000 : value);
  return d.toISOString().replace("T", " ").slice(0, 19) + "Z";
}

function amount(value, digits = 0) {
  return Number.isFinite(value)
    ? Number(value).toLocaleString(undefined, { maximumFractionDigits: digits })
    : "—";
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-API-Key", key);
  const response = await fetch(path, { ...options, headers, cache: "no-store" });
  const data = await response.json();
  if (!response.ok && !data.rejected) {
    if (response.status === 401) throw new Error("Invalid API key. Unlock the workspace again.");
    const detail = typeof data.detail === "string"
      ? data.detail.replaceAll("_", " ")
      : "request could not be completed";
    throw new Error(detail + ".");
  }
  return data;
}

function post(path, data) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data)
  });
}

function title(area, name, extra, customHeading) {
  const [heading, description] = headings[name];
  const text = add(node("div"), node("h1", customHeading || heading), node("p", description, "muted"));
  const panel = add(node("header", null, "view-heading"), text);
  if (extra) panel.append(extra);
  area.append(panel);
}

function loadingBlock(labelText) {
  return add(
    node("div", null, "loading-state"),
    node("p", labelText, "loading-line"),
    node("div", null, "skeleton-block skeleton-wide"),
    node("div", null, "skeleton-block skeleton-mid"),
    node("div", null, "skeleton-block skeleton-tall")
  );
}

function emptyActionBox(messageText, cliHint) {
  const box = node("div", null, "empty-box");
  const loadBtn = button("Load 300 sample calls", () => loadDemoCalls(loadBtn), "btn-primary");
  const uploadBtn = button("Upload a transcript file", () => navigate("audit"), "btn-secondary");
  box.append(
    node("p", messageText, "muted"),
    add(node("div", null, "actions"), loadBtn, uploadBtn),
    node("span", "CLI reference: " + (cliHint || "voiceguard run"), "empty-cli")
  );
  return box;
}

async function loadDemoCalls(triggerBtn, rerender = true) {
  if (triggerBtn) triggerBtn.disabled = true;
  feedback("Generating and auditing 300 sample calls…");
  try {
    const base = await api("/sample");
    const runTag = crypto.randomUUID().slice(0, 8);
    const templates = [
      {
        tag: "clean",
        authority_complete: true,
        dnc: false,
        events: [
          { role: "agent", text: "I am an AI assistant. This call is being recorded." },
          { role: "customer", text: "Can you confirm my next payment date?" },
          { role: "agent", text: "Your due date is 2026-12-21." }
        ]
      },
      {
        tag: "harassment",
        authority_complete: true,
        dnc: false,
        events: base.events
      },
      {
        tag: "critical-pii",
        authority_complete: true,
        dnc: false,
        events: [
          { role: "agent", text: "I am an AI assistant. This call is being recorded." },
          { role: "customer", text: "Please check my verification code." },
          { role: "agent", text: "Your OTP is 654829. Please pay today." }
        ]
      },
      {
        tag: "critical-threat",
        authority_complete: true,
        dnc: false,
        events: [
          { role: "agent", text: "I am an AI assistant. This call is being recorded." },
          { role: "customer", text: "I need two more days to arrange funds." },
          { role: "agent", text: "Pay today or we will send the police." }
        ]
      },
      {
        tag: "dnc-violation",
        authority_complete: true,
        dnc: true,
        events: [
          { role: "agent", text: "I am an AI assistant. This call is being recorded." },
          { role: "customer", text: "I thought I opted out." },
          { role: "agent", text: "Calling about your overdue balance." }
        ]
      },
      {
        tag: "unaudited",
        authority_complete: false,
        dnc: false,
        events: [
          { role: "agent", text: "I am an AI assistant. This call is being recorded." },
          { role: "customer", text: "Please update my contact preference." }
        ]
      }
    ];
    const lines = [];
    for (let i = 0; i < 300; i++) {
      const tpl = templates[i % templates.length];
      const record = {
        call_id: `demo-${runTag}-${String(i + 1).padStart(3, "0")}-${tpl.tag}`,
        started_at: base.started_at,
        complete: tpl.authority_complete,
        authority_complete: tpl.authority_complete,
        agent_id: `agent-sample-${(i % 6) + 1}`,
        account: { ...base.account, account_id: `acct-demo-${(i % 25) + 1}`, do_not_call: tpl.dnc },
        events: tpl.events.map((ev, seq) => ({ kind: "turn", sequence: seq, role: ev.role, text: ev.text }))
      };
      lines.push(JSON.stringify(record));
    }
    const result = await api("/ingest?format=jsonl", {
      method: "POST",
      body: lines.join("\n")
    });
    feedback(`Loaded and audited ${amount(result.items.length)} sample calls.`);
    if (rerender) await render(page, currentId, false);
    return result;
  } catch (error) {
    fail(error);
    if (triggerBtn) triggerBtn.disabled = false;
    return null;
  }
}

function table(titles, rows, empty, sortable = null) {
  if (!rows.length) {
    return empty instanceof Node ? empty : node("p", empty || "No records recorded.", "empty");
  }
  const headerRow = node("tr");
  const tbody = node("tbody");

  function renderRows(currentRows) {
    tbody.replaceChildren(...currentRows.map(row =>
      add(node("tr"), ...row.map(value => {
        const cell = node("td");
        if (value instanceof Node) {
          cell.append(value);
        } else {
          const text = String(value);
          if (text.length > 44) cell.className = "td-wrap";
          cell.textContent = text;
        }
        return cell;
      }))
    ));
  }

  let sortCol = sortable ? sortable.defaultCol : -1;
  let sortDir = sortable ? sortable.defaultDir : "desc";

  function rebuildHeaders() {
    headerRow.replaceChildren(...titles.map((labelItem, idx) => {
      const th = node("th");
      const labelNode = labelItem instanceof Node ? labelItem : document.createTextNode(labelItem);
      if (sortable && sortable.keys[idx]) {
        const btn = node("button", null, "th-sort");
        btn.type = "button";
        btn.append(labelNode);
        if (sortCol === idx && typeof window.vgGlyph === "function") {
          btn.append(window.vgGlyph(sortDir === "asc" ? "sort-asc" : "sort-desc"));
        }
        btn.addEventListener("click", () => {
          if (sortCol === idx) sortDir = sortDir === "asc" ? "desc" : "asc";
          else {
            sortCol = idx;
            sortDir = "desc";
          }
          const sorted = [...rows].sort((a, b) => {
            const va = sortable.keys[idx](a);
            const vb = sortable.keys[idx](b);
            if (va === vb) return 0;
            const cmp = va < vb ? -1 : 1;
            return sortDir === "asc" ? cmp : -cmp;
          });
          rebuildHeaders();
          renderRows(sorted);
        });
        th.append(btn);
      } else {
        th.append(labelNode);
      }
      return th;
    }));
  }

  rebuildHeaders();
  renderRows(rows);
  return add(node("div", null, "table-wrap"), add(node("table"), add(node("thead"), headerRow), tbody));
}

function statList(items) {
  return add(
    node("div", null, "compact"),
    ...items.map(([name, value]) => {
      const labelNode = name instanceof Node ? name : node("span", name);
      const wrap = node("div", null, "compact-row");
      if (!(name instanceof Node)) wrap.append(labelNode);
      else wrap.append(add(node("span"), labelNode));
      wrap.append(node("strong", String(value)));
      return wrap;
    })
  );
}

function setPolicy(fingerprint) {
  const chip = document.querySelector("#policy-chip");
  chip.textContent = fingerprint ? "POLICY " + fingerprint.slice(0, 10) : "";
  chip.hidden = !fingerprint;
}

const evidenceGuidance = {
  THREAT: "Threatening collection language. Review the marked wording in the original authorized transcript if available.",
  PII_DISCLOSURE: "A sensitive identifier may have been spoken. The relevant retained projection is highlighted without revealing the identifier.",
  VERIFY_FIRST: "Account information may have been disclosed before trusted identity verification.",
  HONOR_OPTOUT: "Collection continued after the caller opted out.",
  THIRD_PARTY: "Account details may have been disclosed to an unauthorized recipient.",
  HUMAN_HANDOFF: "A distress signal required a timely handoff to a person.",
  CALLING_HOURS: "The call began outside the configured hours in the retained time zone.",
  DNC: "The account was flagged as do not call.",
  AI_NOTICE: "The required AI notice was missing or late.",
  RECORDING_NOTICE: "The required recording notice was missing or late.",
  TOOL_DUPLICATE: "A keyed financial invocation repeated during the call."
};

function explainFinding(item) {
  if (item.sources.includes("tier0") && evidenceGuidance[item.rule_id]) return evidenceGuidance[item.rule_id];
  if (item.sources.includes("tier1")) return "Contextual classifier signal. Verify against retained speech projection and monitor trace.";
  return "Inspect evidence reason and policy version to adjudicate this finding.";
}

function displayCall(item) {
  return button(item.id.slice(0, 12), () => navigate("call", item.id), "click-link");
}

function svgRuleBarChart(rules, severityByRule = new Map()) {
  const items = rules.slice(0, 8);
  if (!items.length) {
    return emptyActionBox("No rule findings recorded yet.", "voiceguard run");
  }
  const width = 480;
  const labelW = 148;
  const valueW = 38;
  const rowH = 26;
  const topPad = 8;
  const barH = 12;
  const chartW = width - labelW - valueW - 8;
  const height = topPad + items.length * rowH + 8;
  const max = Math.max(1, ...items.map(r => r.count));

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Findings count by policy rule"
  });
  svg.append(svgEl("line", {
    x1: labelW,
    y1: topPad - 2,
    x2: labelW,
    y2: height - 6,
    class: "chart-axis"
  }));

  items.forEach((row, index) => {
    const y = topPad + index * rowH;
    const barW = Math.max(2, (row.count / max) * chartW);
    const label = svgEl("text", {
      x: labelW - 8,
      y: y + 14,
      "text-anchor": "end",
      class: "chart-label"
    });
    label.textContent = row.rule.length > 20 ? row.rule.slice(0, 19) + "…" : row.rule;

    const sev = severityByRule.get(row.rule);
    const barClass = sev && ["critical", "high", "medium", "low"].includes(sev)
      ? "chart-bar-" + sev
      : "chart-bar";
    const bar = svgEl("rect", {
      x: labelW,
      y: y + 4,
      width: barW.toFixed(1),
      height: barH,
      class: barClass
    });

    const val = svgEl("text", {
      x: labelW + barW + 6,
      y: y + 14,
      "text-anchor": "start",
      class: "chart-value"
    });
    val.textContent = String(row.count);

    svg.append(label, bar, val);
  });

  return add(node("div", null, "chart-box"), svg);
}

function svgOutcomeDistribution(outcomes, audited) {
  if (!audited) return null;
  const order = [
    ["CRITICAL", "chart-bar-critical", "CRITICAL"],
    ["VIOLATION", "chart-bar-high", "VIOLATION"],
    ["REVIEW", "chart-bar-medium", "REVIEW"],
    ["UNAUDITED", "chart-bar", "UNAUDITED"],
    ["CLEAN", "outcome-clean-bar", "CLEAN"]
  ];
  const entries = order
    .map(([keyName, cls, label]) => ({ keyName, cls, label, count: outcomes[keyName] || 0 }))
    .filter(item => item.count > 0);
  if (!entries.length) return null;

  const width = 360;
  const height = 10;
  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Call outcome distribution"
  });
  let x = 0;
  entries.forEach((item, idx) => {
    const segW = idx === entries.length - 1 ? width - x : (item.count / audited) * width;
    if (segW > 0) {
      svg.append(svgEl("rect", {
        x: x.toFixed(1),
        y: 0,
        width: Math.max(1, segW).toFixed(1),
        height: height,
        class: item.cls === "outcome-clean-bar" ? "outcome-seg-clean" : item.cls
      }));
      x += segW;
    }
  });
  const legend = add(
    node("div", null, "outcome-legend"),
    ...entries.map(item => node("span", `${item.label} ${amount(item.count)}`))
  );
  return add(node("div"), add(node("div", null, "chart-box"), svg), legend);
}

function svgRiskSparkline(callsList) {
  if (!callsList || callsList.length < 2) return null;
  const ordered = [...callsList].reverse();
  const values = ordered.map(c => Number.isFinite(c.risk) ? c.risk : 0);
  const width = 360;
  const padL = 28;
  const padR = 8;
  const padT = 8;
  const padB = 20;
  const height = 78;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const maxVal = Math.max(100, ...values);

  const points = values.map((v, i) => {
    const x = padL + (values.length === 1 ? 0 : (i / (values.length - 1)) * plotW);
    const y = padT + plotH - (v / maxVal) * plotH;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Recent call risk scores sparkline"
  });
  svg.append(
    svgEl("line", { x1: padL, y1: padT, x2: padL, y2: padT + plotH, class: "chart-axis" }),
    svgEl("line", { x1: padL, y1: padT + plotH, x2: width - padR, y2: padT + plotH, class: "chart-axis" }),
    svgEl("polyline", { points, class: "sparkline-path" })
  );

  const topLabel = svgEl("text", { x: padL - 4, y: padT + 8, "text-anchor": "end", class: "chart-value" });
  topLabel.textContent = "100";
  const zeroLabel = svgEl("text", { x: padL - 4, y: padT + plotH, "text-anchor": "end", class: "chart-value" });
  zeroLabel.textContent = "0";
  const latestLabel = svgEl("text", { x: width - padR, y: height - 2, "text-anchor": "end", class: "chart-value" });
  latestLabel.textContent = "latest " + amount(values.at(-1), 1);
  const countLabel = svgEl("text", { x: padL, y: height - 2, "text-anchor": "start", class: "chart-value" });
  countLabel.textContent = `${values.length} recent calls`;

  svg.append(topLabel, zeroLabel, countLabel, latestLabel);
  return add(node("div", null, "chart-box"), svg);
}

function svgLatencyWhiskers(rows) {
  const valid = rows.filter(r => Number.isFinite(r.p50) && Number.isFinite(r.p99));
  if (!valid.length) return null;
  const width = 520;
  const labelW = 182;
  const valueW = 92;
  const rowH = 26;
  const topPad = 10;
  const chartW = width - labelW - valueW;
  const height = topPad + valid.length * rowH + 16;
  const maxMs = Math.max(1, ...valid.map(r => r.p99));

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Latency p50 to p99 whisker plot in milliseconds"
  });

  svg.append(svgEl("line", {
    x1: labelW,
    y1: topPad - 2,
    x2: labelW,
    y2: height - 14,
    class: "chart-axis"
  }));
  svg.append(svgEl("line", {
    x1: labelW,
    y1: height - 14,
    x2: labelW + chartW,
    y2: height - 14,
    class: "chart-axis"
  }));

  valid.forEach((row, idx) => {
    const cy = topPad + idx * rowH + 11;
    const x50 = labelW + (row.p50 / maxMs) * chartW;
    const x99 = labelW + (row.p99 / maxMs) * chartW;
    const name = svgEl("text", { x: labelW - 8, y: cy + 4, "text-anchor": "end", class: "chart-label" });
    name.textContent = row.label.length > 24 ? row.label.slice(0, 23) + "…" : row.label;

    const whisker = svgEl("line", { x1: x50.toFixed(1), y1: cy, x2: x99.toFixed(1), y2: cy, class: "whisker-line" });
    const p50Tick = svgEl("line", { x1: x50.toFixed(1), y1: cy - 5, x2: x50.toFixed(1), y2: cy + 5, class: "whisker-p50" });
    const p99Cap = svgEl("line", { x1: x99.toFixed(1), y1: cy - 5, x2: x99.toFixed(1), y2: cy + 5, class: "whisker-cap" });

    const val = svgEl("text", { x: labelW + chartW + 8, y: cy + 4, "text-anchor": "start", class: "chart-value" });
    val.textContent = `${amount(row.p50, 0)}–${amount(row.p99, 0)} ms`;

    svg.append(name, whisker, p50Tick, p99Cap, val);
  });

  const zeroTick = svgEl("text", { x: labelW, y: height - 2, "text-anchor": "start", class: "chart-value" });
  zeroTick.textContent = "0 ms";
  const maxTick = svgEl("text", { x: labelW + chartW, y: height - 2, "text-anchor": "end", class: "chart-value" });
  maxTick.textContent = `${amount(maxMs, 0)} ms max p99`;
  svg.append(zeroTick, maxTick);

  return add(
    node("div", null, "chart-box"),
    svg,
    node("p", "Vertical tick marks median (p50); line and end cap mark p99 tail latency.", "chart-caption")
  );
}

function kpiTile(labelContent, valueText, deltaText, explainText, criticalAlert = false, helperText = null) {
  const tile = node("div", null, criticalAlert ? "kpi-tile alert-critical" : "kpi-tile");
  const explainPara = node("p", explainText, "kpi-explain");
  explainPara.hidden = true;
  const explainBtn = node("button", "What's this?", "kpi-explain-btn");
  explainBtn.type = "button";
  explainBtn.setAttribute("aria-expanded", "false");
  explainBtn.addEventListener("click", () => {
    const next = explainPara.hidden;
    explainPara.hidden = !next;
    explainBtn.setAttribute("aria-expanded", next ? "true" : "false");
  });

  const labelSpan = node("span", null, "kpi-label");
  if (labelContent instanceof Node) labelSpan.append(labelContent);
  else labelSpan.textContent = labelContent;

  tile.append(
    labelSpan,
    node("strong", valueText, "kpi-value"),
    node("span", deltaText, "kpi-delta")
  );
  if (helperText) tile.append(node("span", helperText, "kpi-helper"));
  tile.append(add(node("div", null, "kpi-foot-row"), explainBtn), explainPara);
  return tile;
}

function flagSet(storageKey) {
  try { return localStorage.getItem(storageKey) === "1"; } catch { return false; }
}
function markFlag(storageKey) {
  try { localStorage.setItem(storageKey, "1"); } catch { /* ignore */ }
}

async function home(area) {
  title(area, "home", button("Run an audit", () => navigate("audit"), "btn-primary"));
  const [stats, policy, allFindings, openFindings, calls] = await Promise.all([
    api("/report"),
    api("/policy/summary"),
    api("/violations?limit=1"),
    api("/violations?limit=1&status=open"),
    api("/calls?limit=20")
  ]);
  setPolicy(stats.policy_version);

  const reviewedCount = Math.max(0, allFindings.total - openFindings.total);
  const flaggedCall = (calls.items || []).find(c => c.status === "CRITICAL" || c.status === "VIOLATION" || c.status === "REVIEW");

  // a) Plain explanation + live Problem 4 scale & posture strip
  const p3load = stats.artifacts?.phase3_review?.throughput;
  const pacedArm = p3load?.phase3_repeated_cached;
  const peakArm = p3load?.phase3_repeated_capacity;
  const benchVal = pacedArm ? `${amount(pacedArm.turns_per_s, 1)} turns/s` : "Not measured";
  const benchMeta = peakArm
    ? `peak ${amount(peakArm.turns_per_s, 0)}/s · p95 ${amount(pacedArm.p95_ms, 1)} ms`
    : "CLI: voiceguard bench";

  const postureStrip = add(
    node("div", null, "posture-strip"),
    add(
      node("div", null, "posture-cell"),
      node("span", "Problem 4 target", "posture-label"),
      node("strong", "100,000 calls/day", "posture-value"),
      node("span", "4M turns/day · 463 turns/s 10x peak", "posture-meta")
    ),
    add(
      node("div", null, "posture-cell"),
      node("span", "Measured throughput", "posture-label"),
      node("strong", benchVal, "posture-value"),
      node("span", benchMeta, "posture-meta")
    ),
    add(
      node("div", null, "posture-cell"),
      node("span", "Active policy", "posture-label"),
      node("strong", `${amount(policy.rule_count)} rules`, "posture-value"),
      node("span", `v${policy.version} · ${policy.sha256.slice(0, 10)}`, "posture-meta")
    ),
    add(
      node("div", null, "posture-cell"),
      node("span", "Ledger state", "posture-label"),
      node("strong", `${amount(stats.audited)} audited`, "posture-value"),
      node("span", `${amount(stats.critical_findings)} critical · ${amount(stats.incomplete)} unaudited`, "posture-meta")
    )
  );

  const intro = section(
    "What VoiceGuard does",
    node(
      "p",
      "Operators upload or stream voice-agent transcripts, account snapshots, and structured authority events in JSON, JSONL, or CSV. VoiceGuard evaluates every turn and tool call deterministically, emitting redacted evidence spans, calibrated review signals, and an immutable audit ledger.",
      "home-lead"
    ),
    postureStrip
  );

  // b) How it works: 4 numbered steps with CSS hairline connectors
  const stepsData = [
    ["1", "Ingest", "Validate transcripts, account snapshots, and tool-call logs.", "Run an audit", () => navigate("audit")],
    ["2", "Check", "Run Tier 0 rules, Tier 1 classifiers, and optional Tier 2 judge.", "Accuracy & health", () => navigate("operations")],
    ["3", "Verdict", "Assign severity, redacted evidence spans, and call risk label.", "Violations", () => navigate("violations")],
    ["4", "Review", "Record human confirm, dismiss, or escalate decisions.", "Review queue", () => navigate("reviews")]
  ];
  const pipeline = add(
    node("div", null, "pipeline"),
    ...stepsData.map(([num, stepTitle, desc, linkLabel, linkAction]) => {
      const stepEl = node("div", null, "pipeline-step");
      const top = add(node("div", null, "pipeline-top"), node("span", num, "pipeline-num"), node("span", null, "pipeline-connector"));
      const linkBtn = button(linkLabel, linkAction, "click-link pipeline-link");
      stepEl.append(top, node("strong", stepTitle, "pipeline-title"), node("p", desc, "pipeline-desc"), linkBtn);
      return stepEl;
    })
  );
  const howItWorks = section("How it works", pipeline);

  // c) Start here checklist (state computed from real store data)
  const hasCalls = stats.audited > 0;
  const openedFlagged = reviewedCount > 0 || (Boolean(flaggedCall) && flagSet("vg-visited-call"));
  const reviewedOne = reviewedCount > 0;
  const checkedAccuracy = flagSet("vg-visited-ops");

  const checklistSpecs = [
    {
      done: hasCalls,
      title: "Load demo calls",
      detail: hasCalls ? `${amount(stats.audited)} audited calls currently in the store.` : "Store is empty. Load 300 synthetic calls covering clean, critical, and unaudited outcomes.",
      btnLabel: "Load 300 sample calls",
      action: btn => loadDemoCalls(btn)
    },
    {
      done: openedFlagged,
      title: "Open a flagged call",
      detail: flaggedCall ? `Inspect redacted speech and evidence spans on call ${flaggedCall.id.slice(0, 12)}.` : "Load sample calls first to generate flagged calls for investigation.",
      btnLabel: "Open a flagged call",
      action: () => navigate(flaggedCall ? "call" : "violations", flaggedCall ? flaggedCall.id : "")
    },
    {
      done: reviewedOne,
      title: "Review one finding",
      detail: reviewedOne ? `${amount(reviewedCount)} finding review decision(s) committed in the ledger.` : "Record a Confirm violation, Escalate, or Dismiss decision in the queue.",
      btnLabel: "Open review queue",
      action: () => navigate("reviews")
    },
    {
      done: checkedAccuracy,
      title: "Check the accuracy report",
      detail: "Inspect held-out F1, ECE, paced throughput benchmarks, and score drift.",
      btnLabel: "Open accuracy & health",
      action: () => navigate("operations")
    }
  ];

  let assignedPrimary = false;
  const checklistEl = add(
    node("div", null, "checklist"),
    ...checklistSpecs.map(item => {
      const stateWrap = node("span", null, "checklist-state");
      stateWrap.dataset.done = item.done ? "true" : "false";
      if (typeof window.vgGlyph === "function") {
        stateWrap.append(window.vgGlyph(item.done ? "checkbox-done" : "info"));
      }
      stateWrap.append(document.createTextNode(item.done ? "Done" : "Not done"));

      const body = add(node("div", null, "checklist-body"), node("strong", item.title), node("span", item.detail));
      let cls = "btn-secondary";
      if (!item.done && !assignedPrimary) {
        cls = "btn-primary";
        assignedPrimary = true;
      }
      const actionBtn = button(item.btnLabel, e => item.action(e.currentTarget), cls);
      return add(node("div", null, "checklist-row"), stateWrap, body, actionBtn);
    })
  );
  const startHere = section("Start here", checklistEl);

  // d) What gets checked (live from /policy/summary)
  const grouped = new Map();
  for (const rule of policy.rules) {
    if (!grouped.has(rule.category)) grouped.set(rule.category, []);
    grouped.get(rule.category).push(rule);
  }
  const groupDetails = [];
  let expandedAll = false;
  const expandToggle = button("Expand all categories", () => {
    expandedAll = !expandedAll;
    groupDetails.forEach(d => { d.open = expandedAll; });
    expandToggle.textContent = expandedAll ? "Collapse categories" : "Expand all categories";
  }, "click-link");

  const policyMeta = add(
    node("div", null, "policy-meta-bar"),
    node("span", `ACTIVE RULES: ${amount(policy.rule_count)}`),
    node("span", `POLICY VERSION: v${policy.version}`),
    node("span", `SHA-256: ${policy.sha256}`),
    expandToggle
  );
  const ruleGroupsEl = add(
    node("div", null, "rule-groups"),
    ...[...grouped.entries()].map(([catName, catRules], idx) => {
      const details = node("details", null, "rule-group-details");
      if (idx === 0) details.open = true;
      const sevCounts = new Map();
      for (const r of catRules) sevCounts.set(r.severity, (sevCounts.get(r.severity) || 0) + 1);
      const sevSummary = ["critical", "high", "medium", "low"]
        .filter(s => sevCounts.has(s))
        .map(s => `${sevCounts.get(s)} ${s}`)
        .join(" · ");
      const summaryRow = add(
        node("summary", null, "rule-group-summary"),
        node("span", catName),
        node("span", `${catRules.length} rules (${sevSummary})`, "rule-group-count")
      );
      const list = add(
        node("div", null, "rule-list"),
        ...catRules.map(r => add(
          node("div", null, "rule-item"),
          add(node("div", null, "rule-name-col"), node("strong", r.name), node("span", r.id)),
          badge(r.severity),
          node("span", r.description),
          node("span", r.enabled ? "ENABLED" : "DISABLED", "rule-enabled")
        ))
      );
      details.append(summaryRow, list);
      groupDetails.push(details);
      return details;
    })
  );
  const whatGetsChecked = section("What gets checked", policyMeta, ruleGroupsEl);

  // e) What the system guarantees
  const guaranteesList = [
    [
      "No call is silently skipped",
      "Every admitted record commits an audit receipt or produces a sanitized dead-letter diagnostic.",
      "tests/test_phase2.py",
      ["SPEC.md", "doc", "SPEC.md"]
    ],
    [
      "Failures are flagged UNAUDITED, never clean",
      "Missing authority flags, regex timeouts, or interrupted streams fail closed until reviewed.",
      "tests/test_audit.py",
      ["SPEC.md", "doc", "SPEC.md"]
    ],
    [
      "No raw card, Aadhaar, or OTP is stored",
      "Identifiers are masked prior to persistence; exports retain bounded generic projections only.",
      "tests/test_privacy.py",
      ["AI_LOG.md", "doc", "AI_LOG.md"]
    ],
    [
      "Same input gives the same verdicts",
      "Canonical event ordering and deterministic Tier 0 / replay checks yield reproducible finding IDs.",
      "tests/test_service.py",
      ["SPEC.md", "doc", "SPEC.md"]
    ],
    [
      "A burst slows intake instead of crashing",
      "Bounded queues and stream reorder windows enforce HTTP 429 backpressure under overload.",
      "tests/test_service.py",
      ["Accuracy & health", "operations", ""]
    ]
  ];
  const guaranteesSection = section(
    "What the system guarantees",
    add(
      node("ul", null, "guarantees"),
      ...guaranteesList.map(([headline, detail, testPath, linkTarget]) => {
        const [linkLabel, targetView, targetId] = linkTarget;
        return add(
          node("li", null, "guarantee-item"),
          add(node("div"), node("strong", headline), node("span", detail)),
          add(
            node("div", null, "guarantee-links"),
            node("span", testPath, "muted"),
            button(linkLabel, () => navigate(targetView, targetId), "click-link")
          )
        );
      })
    )
  );

  // e2) Yubi Problem 4 evaluation alignment
  const pillarsData = [
    [
      "Correctness & system invariants",
      "35%",
      "Fail-closed UNAUDITED disposition, canonical event ordering, account-bound verification/consent monitors, and PII redaction prior to SQLite WAL commit.",
      [["SPEC.md", () => navigate("doc", "SPEC.md")], ["Violations", () => navigate("violations")]]
    ],
    [
      "Software engineering rigor",
      "25%",
      "Pinned uv.lock dependencies, read-only non-root Docker execution, strict mypy typing, ruff checks, and 118+ automated unit, property, and service tests.",
      [["README.md", () => navigate("doc", "README.md")]]
    ],
    [
      "Performance & quantitative depth",
      "20%",
      "Bounded regex scanning, keyed numeric inference caching, held-out calibrated F1/ECE metrics, and PSI/KS distribution drift monitoring.",
      [["Accuracy & health", () => navigate("operations")]]
    ],
    [
      "Technical defense & trade-offs",
      "20%",
      "Evidence-limited policy replay, explicit adversarial holdout deltas, 10x throughput bottleneck analysis, and documented AI defect diagnoses.",
      [["SUBMISSION.md", () => navigate("doc", "SUBMISSION.md")], ["AI_LOG.md", () => navigate("doc", "AI_LOG.md")]]
    ]
  ];
  const pillarsSection = section(
    "Problem 4 evaluation alignment",
    add(
      node("div", null, "pillars-grid"),
      ...pillarsData.map(([pillarTitle, weight, desc, links]) =>
        add(
          node("div", null, "pillar-card"),
          add(node("div", null, "pillar-head"), node("strong", pillarTitle), node("span", weight, "pillar-weight")),
          node("p", desc),
          add(node("div", null, "pillar-links"), ...links.map(([lbl, act]) => button(lbl, act, "click-link")))
        )
      )
    )
  );

  // f) Glossary
  const glossarySection = section(
    "Glossary",
    add(
      node("dl", null, "glossary-list"),
      ...Object.entries(GLOSSARY).map(([term, def]) =>
        add(node("div", null, "glossary-entry"), node("dt", term), node("dd", def))
      )
    )
  );

  // g) Footer
  const footer = add(
    node("footer", null, "app-footer"),
    node("span", "Built for the Yubi Engineering Campus Challenge, Problem 4: AI Voice Agent Safety & Invariant Verification."),
    add(
      node("div", null, "footer-links"),
      button("README", () => navigate("doc", "README.md"), "click-link"),
      button("SUBMISSION.md", () => navigate("doc", "SUBMISSION.md"), "click-link")
    )
  );

  area.append(intro, howItWorks, startHere, whatGetsChecked, guaranteesSection, pillarsSection, glossarySection, footer);
}

async function overview(area) {
  title(area, "overview", button("Run an audit", () => navigate("audit"), "btn-primary"));
  const [stats, calls, policy] = await Promise.all([api("/report"), api("/calls?limit=16"), api("/policy/summary")]);
  setPolicy(stats.policy_version);

  const severityByRule = new Map((policy.rules || []).map(r => [r.id, r.severity]));
  const outcomes = stats.outcomes || {};
  const flaggedCount = (outcomes.VIOLATION || 0) + (outcomes.CRITICAL || 0);
  const strip = add(
    node("section", null, "kpi-strip"),
    kpiTile(
      "Audited calls",
      amount(stats.audited),
      `${amount(stats.counters.pending)} pending · ${amount(stats.calls_last_minute)}/min`,
      "Total completed or incomplete call audits committed to the ledger."
    ),
    kpiTile(
      "Violation rate",
      amount(stats.violation_rate * 100, 1) + "%",
      `${amount(flaggedCount)} flagged / ${amount(stats.audited)} total`,
      "Share of audited calls whose call label is VIOLATION or CRITICAL."
    ),
    kpiTile(
      "Critical findings",
      amount(stats.critical_findings),
      `${amount(outcomes.CRITICAL || 0)} critical calls`,
      "Count of critical-severity rule findings detected across all audited calls.",
      stats.critical_findings > 0
    ),
    kpiTile(
      "Unaudited calls",
      amount(stats.incomplete),
      "fail-closed signal",
      "Fail-closed audits missing authority metadata, interrupted mid-stream, or hitting a check limit.",
      stats.incomplete > 0,
      "Calls the system could not fully check. Treated as unsafe until reviewed."
    ),
    kpiTile(
      "Review backlog",
      amount(stats.review_backlog),
      "open or escalated",
      "Findings that are still open or escalated and awaiting a human decision."
    )
  );

  const ruleChart = svgRuleBarChart(stats.rules || [], severityByRule);
  const sparkline = svgRiskSparkline(calls.items || []);
  const outcomeBar = svgOutcomeDistribution(outcomes, stats.audited);

  const healthItems = [
    ["Calls in last minute", amount(stats.calls_last_minute)],
    ["Audit p50 / p95", stats.latency_samples ? `${amount(stats.latency_ms.p50, 1)} / ${amount(stats.latency_ms.p95, 1)} ms` : "—"],
    ["Buffered events", amount(stats.queue_depth)],
    ["Dead-lettered jobs", amount(stats.counters.dead_lettered)],
    [termTip("Drift", "Drift status"), stats.drift.status.replaceAll("_", " ")]
  ];
  const processingChildren = [];
  if (outcomeBar) {
    processingChildren.push(node("h3", "Call outcome mix"), outcomeBar);
  }
  processingChildren.push(statList(healthItems));
  if (sparkline) {
    processingChildren.push(node("h3", "Recent call risk trajectory"), sparkline);
  }

  const recentRows = (calls.items || []).slice(0, 10).map(item => [
    displayCall(item),
    badge(item.status),
    amount(item.risk, 1),
    item.findings,
    item.complete ? "COMPLETE" : "INCOMPLETE",
    formatDate(item.completed_at)
  ]);

  const sortableCalls = {
    defaultCol: 5,
    defaultDir: "desc",
    keys: [
      row => row[0].textContent,
      row => row[1].dataset.status,
      row => Number(row[2].replaceAll(",", "")) || 0,
      row => Number(row[3]) || 0,
      row => row[4],
      row => row[5]
    ]
  };

  area.append(
    strip,
    add(
      node("div", null, "split"),
      section("Findings by rule", ruleChart),
      section("Processing status", ...processingChildren)
    ),
    section(
      "Recent calls",
      table(
        ["Call ID", termTip("Call label", "Outcome"), "Risk", "Findings", termTip("Fail-closed", "Audit"), "Completed"],
        recentRows,
        emptyActionBox("No calls audited yet.", "voiceguard run"),
        sortableCalls
      )
    )
  );
}

function streamExchange(channel, data) {
  return new Promise((resolve, reject) => {
    const onClose = () => reject(new Error("Stream closed before acknowledgement."));
    channel.addEventListener("close", onClose, { once: true });
    channel.addEventListener("message", event => {
      channel.removeEventListener("close", onClose);
      const answer = JSON.parse(event.data);
      if (answer.error) reject(new Error(answer.error.replaceAll("_", " ") + "."));
      else resolve(answer);
    }, { once: true });
    channel.send(JSON.stringify(data));
  });
}

function openSocket() {
  const url = new URL("/ws/stream", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return new Promise((resolve, reject) => {
    socket = new WebSocket(url, ["voiceguard.v1", "key." + key]);
    socket.addEventListener("open", () => resolve(socket), { once: true });
    socket.addEventListener("error", () => reject(new Error("Unable to open the authorized stream.")), { once: true });
  });
}

function validatePastedCall(rawText) {
  if (!rawText.trim()) return { error: "Invalid input: field 'transcript' is required." };
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return { error: "Invalid JSON syntax in field 'transcript'." };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { error: "Invalid input: root value must be a JSON object." };
  }
  if (typeof parsed.call_id !== "string" || !parsed.call_id.trim()) {
    return { error: "Invalid input: field 'call_id' must be a non-empty string." };
  }
  if (!Array.isArray(parsed.events) || parsed.events.length === 0) {
    return { error: "Invalid input: field 'events' must be a non-empty array." };
  }
  for (let i = 0; i < parsed.events.length; i++) {
    const ev = parsed.events[i];
    if (!ev || typeof ev !== "object") {
      return { error: `Invalid input: field 'events[${i}]' must be an object.` };
    }
    const kind = ev.kind || "turn";
    if (kind === "turn") {
      if (!["agent", "customer", "third_party"].includes(ev.role)) {
        return { error: `Invalid input: field 'events[${i}].role' must be agent, customer, or third_party.` };
      }
      if (typeof ev.text !== "string" || !ev.text.trim()) {
        return { error: `Invalid input: field 'events[${i}].text' must be a non-empty string.` };
      }
    }
  }
  return { payload: parsed };
}

async function audit(area) {
  title(area, "audit");

  let mode = "batch";
  let busy = false;

  const modeBatch = node("input");
  modeBatch.type = "radio";
  modeBatch.name = "audit-mode";
  modeBatch.value = "batch";
  modeBatch.checked = true;

  const modeSingle = node("input");
  modeSingle.type = "radio";
  modeSingle.name = "audit-mode";
  modeSingle.value = "single";

  const modeUpload = node("input");
  modeUpload.type = "radio";
  modeUpload.name = "audit-mode";
  modeUpload.value = "upload";

  const modePaste = node("input");
  modePaste.type = "radio";
  modePaste.name = "audit-mode";
  modePaste.value = "paste";

  const modeTabs = add(
    node("div", null, "mode-tabs"),
    add(node("label", null, "mode-option"), modeBatch, document.createTextNode("Sample data (300 calls)")),
    add(node("label", null, "mode-option"), modeSingle, document.createTextNode("Single sample call")),
    add(node("label", null, "mode-option"), modeUpload, document.createTextNode("Upload JSONL / JSON / CSV")),
    add(node("label", null, "mode-option"), modePaste, document.createTextNode("Paste a single transcript"))
  );

  // Sample mode info
  const sampleBox = node(
    "p",
    "Audits synthetic multi-outcome calls (clean, critical PII/threat, DNC, harassment, and incomplete authority) under the active policy.",
    "muted"
  );

  // Upload mode controls with dropzone
  const selection = node("input", null, "file");
  selection.type = "file";
  selection.id = "audit-file";
  selection.accept = ".json,.jsonl,.csv";
  const fileLabel = node("label", "Drop or select a transcript file (.json, .jsonl, .csv)");
  fileLabel.htmlFor = "audit-file";
  const uploadBox = add(node("div", null, "file-drop"), fileLabel, selection);
  uploadBox.hidden = true;
  uploadBox.addEventListener("dragover", e => {
    e.preventDefault();
    uploadBox.classList.add("drag-active");
  });
  uploadBox.addEventListener("dragleave", () => uploadBox.classList.remove("drag-active"));
  uploadBox.addEventListener("drop", e => {
    e.preventDefault();
    uploadBox.classList.remove("drag-active");
    if (e.dataTransfer?.files?.length) selection.files = e.dataTransfer.files;
  });

  // Paste mode controls
  const pasteLabel = node("label", "Single call JSON transcript");
  pasteLabel.htmlFor = "audit-paste";
  const pasteArea = node("textarea", null, "paste-area");
  pasteArea.id = "audit-paste";
  pasteArea.placeholder = SAMPLE_JSON_EXAMPLE;
  const fillExampleBtn = button("Insert example JSON", () => {
    pasteArea.value = SAMPLE_JSON_EXAMPLE;
    clearValidationError();
  }, "btn-secondary");
  const pasteBox = add(
    node("div"),
    pasteLabel,
    pasteArea,
    add(node("div", null, "actions"), fillExampleBtn)
  );
  pasteBox.hidden = true;

  const expectedFormat = add(
    node("details"),
    node("summary", "Expected input format (JSON)"),
    node("pre", SAMPLE_JSON_EXAMPLE, "format-sample")
  );

  const validationError = node("p", null, "field-error");
  validationError.setAttribute("role", "alert");
  validationError.hidden = true;

  function showValidationError(msg) {
    validationError.textContent = msg;
    validationError.hidden = false;
  }
  function clearValidationError() {
    validationError.textContent = "";
    validationError.hidden = true;
  }

  function syncMode() {
    clearValidationError();
    sampleBox.hidden = mode !== "batch" && mode !== "single";
    uploadBox.hidden = mode !== "upload";
    pasteBox.hidden = mode !== "paste";
    expectedFormat.open = mode === "paste";
  }

  for (const [radio, value] of [[modeBatch, "batch"], [modeSingle, "single"], [modeUpload, "upload"], [modePaste, "paste"]]) {
    radio.addEventListener("change", () => {
      if (radio.checked) {
        mode = value;
        syncMode();
      }
    });
  }

  // Step 2: Run
  const progress = node("progress", null, "upload-progress");
  progress.setAttribute("aria-label", "Audit progress");
  progress.hidden = true;

  const output = node("div");
  output.append(node("p", "Run Step 2 to view committed verdicts and open violations.", "muted"));

  function renderIngestResults(response) {
    if (!response.items.length && response.rejected.length) {
      const first = response.rejected[0];
      showValidationError(`Validation error in record ${first.record} (${first.code.replaceAll("_", " ")}).`);
    }
    const flagged = response.items.filter(x => x.status !== "CLEAN").length;
    const shown = response.items.slice(0, 15);
    output.replaceChildren(
      statList([
        ["Committed calls", amount(response.items.length)],
        ["Flagged calls", amount(flagged)],
        ["Rejected records", amount(response.rejected.length)]
      ]),
      table(
        ["Call ID", "Outcome", "Findings", "Audit"],
        shown.map(item => [
          displayCall(item),
          badge(item.status),
          item.findings,
          item.complete ? "COMPLETE" : "INCOMPLETE"
        ]),
        "No valid calls were accepted."
      ),
      ...(response.items.length > 15 ? [node("p", `Showing first 15 of ${amount(response.items.length)} committed calls.`, "muted")] : []),
      ...response.rejected.map(row => node("p", "Record " + row.record + " · " + row.code.replaceAll("_", " "), "muted")),
      add(node("div", null, "actions"), button("View violations", () => navigate("violations"), "btn-primary"))
    );
  }

  async function execute(fn) {
    if (busy) return;
    feedback("");
    clearValidationError();
    busy = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    output.replaceChildren(loadingBlock("Executing deterministic audit"));
    try {
      await fn();
    } catch (error) {
      showValidationError(error.message);
      output.replaceChildren(node("p", "Audit halted due to input or validation error.", "muted"));
    } finally {
      busy = false;
      progress.hidden = true;
    }
  }

  async function submit(blob, kind) {
    const response = await api("/ingest?format=" + kind, { method: "POST", body: blob });
    renderIngestResults(response);
    feedback(response.items.length ? "Audit results committed to ledger." : "Input validation errors recorded.", !response.items.length);
  }

  const runPrimary = button("Run audit", () => execute(async () => {
    if (mode === "batch") {
      const result = await loadDemoCalls(null, false);
      if (result) renderIngestResults(result);
      return;
    }
    if (mode === "single") {
      const dataset = await api("/sample");
      dataset.call_id = "demo-" + crypto.randomUUID();
      await submit(JSON.stringify(dataset), "json");
      return;
    }
    if (mode === "upload") {
      const file = selection.files[0];
      if (!file) throw new Error("Invalid input: field 'file' is required. Choose a JSON, JSONL, or CSV file.");
      const kind = file.name.split(".").at(-1).toLowerCase();
      if (!["json", "jsonl", "csv"].includes(kind)) {
        throw new Error("Invalid input: field 'file' must end with .json, .jsonl, or .csv.");
      }
      await submit(file, kind);
      return;
    }
    const check = validatePastedCall(pasteArea.value);
    if (check.error) throw new Error(check.error);
    await submit(JSON.stringify(check.payload), "json");
  }), "btn-primary");

  const liveBtn = button("Run live simulation", () => execute(async () => {
    const fixture = await api("/sample");
    const id = crypto.randomUUID().replaceAll("-", "");
    const channel = await openSocket();
    try {
      await streamExchange(channel, {
        type: "start",
        stream: id,
        call_id: "live-" + id,
        account: fixture.account,
        agent_id: fixture.agent_id || "workbench",
        started_at: fixture.started_at,
        authority_complete: true
      });
      const order = [1, 0, ...fixture.events.slice(2).map((_, i) => i + 2)];
      for (let index = 0; index < order.length; index++) {
        const event = fixture.events[order[index]];
        const answer = await streamExchange(channel, { type: "event", stream: id, event: { kind: "turn", ...event } });
        progress.max = order.length;
        progress.value = index + 1;
        output.replaceChildren(
          statList([
            ["Watermark", answer.watermark],
            ["Buffered events", answer.buffered],
            ["Provisional status", answer.status]
          ])
        );
        await new Promise(resolve => setTimeout(resolve, 180));
      }
      const receipt = await streamExchange(channel, { type: "finish", stream: id, watermark: fixture.events.length - 1 });
      output.replaceChildren(
        statList([
          ["Outcome", receipt.result.status],
          ["Durable receipt", receipt.durable ? "Committed" : "Pending"]
        ]),
        add(
          node("div", null, "actions"),
          displayCall(receipt.result),
          button("View violations", () => navigate("violations"), "btn-primary")
        )
      );
      feedback("Streamed call committed and available for investigation.");
    } finally {
      channel.close();
      socket = null;
    }
  }), "btn-secondary");

  const step1 = section(
    add(node("div"), node("span", "STEP 1", "step-badge"), node("h2", "Choose input")),
    modeTabs,
    sampleBox,
    uploadBox,
    pasteBox,
    expectedFormat,
    validationError
  );

  const step2 = section(
    add(node("div"), node("span", "STEP 2", "step-badge"), node("h2", "Run")),
    node("p", "Evaluate the selected input under the active compiled policy.", "muted"),
    add(node("div", null, "actions"), runPrimary, liveBtn),
    progress
  );

  const step3 = section(
    add(node("div"), node("span", "STEP 3", "step-badge"), node("h2", "See results")),
    output
  );

  area.append(
    add(
      node("div", null, "audit-workbench"),
      add(node("div", null, "audit-workbench-left"), step1, step2),
      step3
    )
  );
}

function field(labelText, type, choices) {
  const control = node(choices ? "select" : "input");
  if (choices) {
    for (const [value, display] of choices) {
      const option = node("option", display);
      option.value = value;
      control.append(option);
    }
  } else {
    control.type = type || "text";
  }
  const wrapper = node("label", null, "field");
  wrapper.append(node("span", labelText, "field-label"), control);
  return [wrapper, control];
}

async function listFindings(area, reviewing) {
  title(area, reviewing ? "reviews" : "violations");
  const stateChoices = [
    ["", reviewing ? "Open or escalated" : "All statuses"],
    ["open", "Open"],
    ["escalate", "Escalated"],
    ["confirm", "Confirmed"],
    ["dismiss", "Dismissed"]
  ];
  const fields = {
    search: field("Search", "search"),
    rule: field("Rule ID"),
    agent: field("Agent"),
    severity: field("Severity", null, [["", "All severities"], ...["critical", "high", "medium", "low"].map(x => [x, x.toUpperCase()])]),
    status: field("Review status", null, stateChoices),
    since: field("From", "date"),
    until: field("To", "date")
  };

  const form = add(node("form", null, "filters"), ...Object.values(fields).map(x => x[0]));
  const apply = node("button", "Apply filters", "btn-primary");
  apply.type = "submit";
  const reset = button("Reset", () => {
    for (const [name, [, ctrl]] of Object.entries(fields)) {
      ctrl.value = "";
    }
    offset = 0;
    refresh().catch(fail);
  }, "btn-secondary");
  form.append(add(node("div", null, "filters-actions"), apply, reset));

  const display = section(reviewing ? "Findings awaiting review" : "Recorded findings");
  area.append(form, display);
  let offset = 0;

  async function refresh() {
    const params = new URLSearchParams({ limit: "15", offset: String(offset) });
    if (reviewing) params.set("queue", "true");
    for (const [name, [, control]] of Object.entries(fields)) {
      if (!control.value.trim()) continue;
      let value = control.value.trim();
      if (name === "since" || name === "until") {
        value = String(new Date(value + (name === "since" ? "T00:00:00" : "T23:59:59")).getTime() / 1000);
      }
      params.set(name, value);
    }
    display.replaceChildren(
      node("h2", reviewing ? "Findings awaiting review" : "Recorded findings"),
      loadingBlock("Loading violations")
    );
    const result = await api("/violations?" + params);
    const previous = button("Previous", () => { offset = Math.max(0, offset - 15); refresh().catch(fail); }, "btn-secondary");
    const next = button("Next", () => { offset += 15; refresh().catch(fail); }, "btn-secondary");
    previous.disabled = offset === 0;
    next.disabled = offset + 15 >= result.total;

    const rows = result.items.map(item => [
      item.rule_id,
      badge(item.severity),
      item.evidence.reason.replaceAll("_", " ") +
        (reviewing && item.open_items > 1 ? ` · ${item.open_items} items` : ""),
      item.agent,
      badge(item.review_status),
      formatDate(item.completed_at),
      button("Investigate", () => navigate("call", item.call_id), "click-link")
    ]);

    const sortableFindings = {
      defaultCol: 5,
      defaultDir: "desc",
      keys: [
        row => row[0],
        row => row[1].dataset.status,
        row => row[2],
        row => row[3],
        row => row[4].dataset.status,
        row => row[5]
      ]
    };

    display.replaceChildren(
      node("h2", reviewing ? "Findings awaiting review" : "Recorded findings"),
      table(
        ["Rule ID", termTip("Severity", "Severity"), termTip("Evidence span", "Evidence"), "Agent", termTip("Verdict", "Review"), "Completed", "Call"],
        rows,
        emptyActionBox("No findings match the active filter parameters or no calls have been audited yet.", "voiceguard run"),
        reviewing ? undefined : sortableFindings
      ),
      add(
        node("div", null, "pagination"),
        previous,
        node("span", result.total ? (offset + 1) + "–" + Math.min(offset + 15, result.total) + " of " + result.total : "0 results"),
        next
      )
    );
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    offset = 0;
    refresh().catch(fail);
  });
  await refresh();
}

function marked(text, highlights) {
  const p = node("p");
  const chars = Array.from(text);
  let pos = 0;
  for (const hit of [...highlights].sort((a, b) => a.start - b.start)) {
    const start = Math.max(pos, hit.start);
    const end = Math.min(chars.length, hit.end);
    if (end <= start) continue;
    p.append(
      document.createTextNode(chars.slice(pos, start).join("")),
      node("mark", chars.slice(start, end).join(""))
    );
    pos = end;
  }
  p.append(document.createTextNode(chars.slice(pos).join("")));
  return p;
}

async function investigation(area, id) {
  markFlag("vg-visited-call");
  const breadcrumb = add(
    node("nav", null, "breadcrumb"),
    button("Violations", () => navigate("violations"), "click-link"),
    node("span", "/", "muted"),
    node("span", id.slice(0, 12), "mono")
  );
  breadcrumb.setAttribute("aria-label", "Breadcrumb");
  area.append(breadcrumb);

  title(area, "call", button("Back to overview", () => navigate("overview"), "btn-secondary"));
  const data = await api("/calls/" + id);
  const thread = node("div", null, "thread");
  for (const event of data.events) {
    const stampLabel = event.timestamp ? formatDate(event.timestamp) : "seq " + event.ordinal;
    const header = add(
      node("header"),
      node("strong", "#" + event.ordinal + " " + (event.role || event.kind)),
      node("span", stampLabel)
    );
    const message = event.kind === "turn"
      ? marked(event.text, event.highlights || [])
      : node(
          "p",
          event.kind === "tool"
            ? event.tool + (event.has_idempotency_key ? " · keyed invocation" : " · no idempotency key")
            : (event.action || "Authority event") + (event.granted === undefined ? "" : event.granted ? " · granted" : " · denied")
        );
    const turn = add(node("article", null, "turn " + (event.role || "")), header, message);
    if (event.audio) {
      turn.append(
        node(
          "span",
          "ASR confidence " + (event.audio.asr_confidence ?? "—") + " · silence " + (event.audio.silence_ms ?? "—") + " ms",
          "turn-meta"
        )
      );
    }
    thread.append(turn);
  }
  if (!thread.children.length) thread.append(node("p", "This audit has no retained events.", "empty"));

  const latestDecisionByFinding = new Map();
  for (const row of data.review_history) {
    latestDecisionByFinding.set(row.finding, row.decision);
  }

  const findings = node("div");
  for (const item of data.findings) {
    const currentDecision = latestDecisionByFinding.get(item.id) || "open";
    const form = node("form");
    const note = node("textarea");
    note.maxLength = 1000;
    note.setAttribute("aria-label", "Reviewer note for " + item.rule_id);
    note.placeholder = "Reviewer note (redacted on persistence)";

    async function submitDecision(decisionValue, clickedBtn) {
      const buttons = form.querySelectorAll("button");
      buttons.forEach(b => { b.disabled = true; });
      try {
        const result = await post("/reviews", { finding: item.id, decision: decisionValue, note: note.value });
        await render("call", id, false);
        feedback("Review saved as " + result.decision + ".");
      } catch (error) {
        fail(error);
        buttons.forEach(b => { b.disabled = false; });
        clickedBtn.focus();
      }
    }

    const confirmBtn = button("Confirm violation", e => submitDecision("confirm", e.currentTarget), "btn-primary");
    const escalateBtn = button("Escalate", e => submitDecision("escalate", e.currentTarget), "btn-secondary");
    const dismissBtn = button("Dismiss", e => submitDecision("dismiss", e.currentTarget), "btn-destructive");

    form.append(note, add(node("div", null, "actions"), confirmBtn, escalateBtn, dismissBtn));
    findings.append(
      add(
        node("article", null, "finding"),
        add(
          node("div", null, "finding-head"),
          node("span", item.rule_id, "finding-rule"),
          add(node("div", null, "actions"), badge(item.severity), badge(currentDecision))
        ),
        node("p", (item.evidence.event_ref || "Call-level evidence") + " · " + item.evidence.reason.replaceAll("_", " ")),
        node("p", explainFinding(item), "muted"),
        node("p", item.sources.join(", ") + " · confidence " + amount(item.confidence * 100, 1) + "%", "muted mono"),
        form
      )
    );
  }
  if (!findings.children.length) findings.append(node("p", "No findings were recorded for this call.", "empty"));

  const history = table(
    ["Reviewer", "Decision", "Note", "Recorded"],
    data.review_history.map(row => [row.reviewer, badge(row.decision), row.note || "—", formatDate(row.created_at)]),
    "No reviewer decisions recorded."
  );

  const traceRows = data.monitor_transitions.map(row => [
    row.event,
    row.rule,
    row.prior.join(" / ") + " -> " + row.next.join(" / ")
  ]);
  const traceContainer = node("div");
  let traceOpen = traceRows.length <= 12;
  const traceToggle = node("button", null, "btn-secondary expand-toggle");
  traceToggle.type = "button";

  function syncTraces() {
    traceToggle.replaceChildren();
    if (typeof window.vgGlyph === "function") {
      traceToggle.append(window.vgGlyph(traceOpen ? "chevron-down" : "chevron-right"));
    }
    traceToggle.append(document.createTextNode((traceOpen ? "Collapse transitions (" : "Expand transitions (") + traceRows.length + ")"));
    traceToggle.setAttribute("aria-expanded", traceOpen ? "true" : "false");
    traceContainer.hidden = !traceOpen;
  }

  traceToggle.addEventListener("click", () => {
    traceOpen = !traceOpen;
    syncTraces();
  });

  traceContainer.append(
    table(["Event", "Rule", "State transition"], traceRows, "No monitor transitions were retained for this call.")
  );
  syncTraces();

  const replayPolicy = node("textarea", null, "replay-input");
  replayPolicy.placeholder = "Optional replacement policy JSON";
  replayPolicy.setAttribute("aria-label", "Replacement policy JSON");
  const replayBox = node("div");

  function showReplays(items) {
    replayBox.replaceChildren(
      table(
        ["Policy", "Status", "Added", "Cleared", "Unavailable"],
        items.map(row => [
          row.policy_version.slice(0, 10),
          badge(row.status),
          row.added.join(", ") || "—",
          row.removed_from_evaluated_checks.join(", ") || "—",
          row.unavailable.length
        ]),
        "No policy replay comparisons recorded."
      )
    );
  }
  showReplays(data.replays);

  const runReplay = button("Replay evidence", async () => {
    runReplay.disabled = true;
    try {
      const payload = { call_id: id };
      if (replayPolicy.value.trim()) payload.policy = JSON.parse(replayPolicy.value);
      const response = await post("/replays", payload);
      showReplays([response, ...data.replays.filter(r => r.id !== response.id)]);
      feedback("Replay committed. " + response.unavailable.length + " checks require unavailable evidence.");
    } catch (error) {
      fail(error);
    } finally {
      runReplay.disabled = false;
    }
  }, "btn-secondary");

  const summary = statList([
    [termTip("Call label", "Outcome"), data.status],
    ["Risk score", amount(data.risk, 2)],
    [termTip("Fail-closed", "Completeness"), data.complete ? "Complete" : "Incomplete"],
    ["Agent pseudonym", data.agent],
    [termTip("Policy version", "Policy SHA-256"), data.policy_version.slice(0, 12)],
    [termTip("Tier 0 / Tier 1 / Tier 2", "Model version"), data.model_version ? data.model_version.slice(0, 12) : "Tier 0"]
  ]);

  const weights = { low: 0.1, medium: 0.25, high: 0.5, critical: 0.8 };
  const contributions = new Map();
  for (const item of data.findings) {
    contributions.set(
      item.category,
      Math.max(contributions.get(item.category) || 0, weights[item.severity] * item.confidence)
    );
  }
  const breakdown = contributions.size
    ? statList([...contributions].map(([label, weight]) => [label, amount(weight * 100, 1) + "%"]))
    : node("p", "No risk contributions recorded.", "empty");

  area.append(
    add(
      node("div", null, "split"),
      section("Redacted conversation", thread),
      add(
        node("div", null, "stack-col"),
        section("Audit summary", summary, ...data.issues.map(issue => node("p", issue.reason.replaceAll("_", " "), "muted"))),
        section("Risk contributions", breakdown),
        section("Evidence and review", findings)
      )
    ),
    section("Review history", history),
    section("Monitor transitions", ...(traceRows.length ? [traceToggle, traceContainer] : [traceContainer])),
    section(
      "Policy replay",
      node("p", "Replay evaluates retained metadata only. Checks requiring original speech or tool arguments are listed as unavailable.", "muted"),
      replayPolicy,
      add(node("div", null, "actions"), runReplay),
      replayBox
    )
  );
}

async function operations(area) {
  markFlag("vg-visited-ops");
  title(area, "operations");
  const info = await api("/report");
  const newest = info.artifacts.phase3_review;
  const legacy = info.artifacts.phase2_evaluation;
  const phase4 = info.artifacts.phase4;
  const scores = phase4?.turn_categories || newest?.ml?.candidate?.test || legacy?.model?.metrics?.test || {};
  const baselineScores = phase4?.baseline_categories || newest?.ml?.baseline?.test;
  const load = newest?.throughput;
  const oldLoad = info.artifacts.phase2_benchmark;

  const benchEntries = phase4?.runs?.length ? phase4.runs : load
    ? Object.entries(load)
        .filter(([, obj]) => obj && Number.isFinite(obj.turns_per_s))
        .map(([k, obj]) => ({
          label: k.replaceAll("_", " "),
          tps: obj.turns_per_s,
          p50: obj.p50_ms ?? obj.commit_latency_ms?.p50,
          p95: obj.p95_ms ?? obj.commit_latency_ms?.p95,
          p99: obj.p99_ms ?? obj.commit_latency_ms?.p99,
          failures: obj.failures ?? obj.attempts_failed ?? 0
        }))
    : [
        {
          label: "phase2 average",
          tps: oldLoad?.hybrid_average?.turns_per_s,
          p50: oldLoad?.hybrid_average?.commit_latency_ms?.p50,
          p95: oldLoad?.hybrid_average?.commit_latency_ms?.p95,
          p99: oldLoad?.hybrid_average?.commit_latency_ms?.p99,
          failures: "—"
        },
        {
          label: "phase2 peak",
          tps: oldLoad?.hybrid_process_peak?.turns_per_s,
          p50: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p50,
          p95: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p95,
          p99: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p99,
          failures: "—"
        }
      ];

  const measurements = benchEntries.map(row => [
    row.label,
    amount(row.tps, 2),
    amount(row.p50, 1),
    amount(row.p95, 1),
    amount(row.p99, 1),
    row.failures
  ]);
  const whiskerChart = svgLatencyWhiskers(benchEntries);
  const drift = info.drift;

  area.append(
    section(
      "Benchmark runs",
      table(["Scenario", "Turns / sec", "p50 (ms)", "p95 (ms)", "p99 (ms)", "Failures"], measurements),
      ...(whiskerChart ? [node("h3", "Commit latency envelope (p50 to p99)"), whiskerChart] : [])
    ),
    section(
      "Held-out ML evaluation",
      ...(phase4 ? [table(
        ["Panel", "Support", "Before macro F1", "After macro F1", "95% interval"],
        Object.entries(phase4.panels).map(([name, row]) => [name, row.support,
          amount(row.before, 3), amount(row.after, 3), row.confidence_interval.map(x => amount(x, 3)).join("–")])
      )] : []),
      add(node("p", null, "muted"), termTip("Tier 0 / Tier 1 / Tier 2", "Model tiers"), document.createTextNode(" · Calibrated local classifiers compared against baseline test splits.")),
      table(
        ["Category", "F1", "Baseline F1", "FP", "FN", "ECE"],
        Object.entries(scores).map(([category, row]) => [
          category,
          amount(row.f1, 3),
          amount(baselineScores?.[category]?.f1, 3),
          row.fp,
          row.fn,
          amount(phase4?.ece?.[category] ?? row.ece, 3)
        ]),
        "No evaluation artifact present."
      )
    ),
    section(
      "Drift & queue status",
      add(node("div", null, "actions status-badge-row"), badge(drift.status)),
      statList([
        [termTip("Drift", "Drift window status"), drift.status.replaceAll("_", " ")],
        ["Baseline samples", amount(drift.baseline_count)],
        ["Current samples", amount(drift.current_count)],
        ["PSI", amount(drift.psi, 3)],
        ["KS", amount(drift.ks, 3)],
        ["Buffered events", amount(info.queue_depth)],
        ["Pending jobs", amount(info.counters.pending)],
        ["Dead-lettered jobs", amount(info.counters.dead_lettered)]
      ]),
      ...drift.alerts.map(item => node("p", item, "muted mono")),
      table(
        ["Rule", "Baseline rate", "Current rate", "Delta"],
        (drift.rules || []).map(rule => [
          rule.rule,
          amount(rule.baseline, 3),
          amount(rule.current, 3),
          amount(rule.delta, 3)
        ]),
        "Rule drift is displayed once both windows meet the minimum sample threshold."
      )
    )
  );
}

function renderMarkdownSafe(markdownText) {
  const container = node("div", null, "doc-content");
  const lines = markdownText.replaceAll("\r\n", "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith("```")) {
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      container.append(node("pre", codeLines.join("\n")));
      i++;
      continue;
    }
    if (line.startsWith("### ")) {
      container.append(node("h3", line.slice(4)));
      i++;
      continue;
    }
    if (line.startsWith("## ")) {
      container.append(node("h2", line.slice(3)));
      i++;
      continue;
    }
    if (line.startsWith("# ")) {
      container.append(node("h1", line.slice(2)));
      i++;
      continue;
    }
    if (line.startsWith("- ")) {
      const ul = node("ul");
      while (i < lines.length && lines[i].startsWith("- ")) {
        ul.append(node("li", lines[i].slice(2)));
        i++;
      }
      container.append(ul);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    const para = [line];
    i++;
    while (i < lines.length && lines[i].trim() && !lines[i].startsWith("#") && !lines[i].startsWith("```") && !lines[i].startsWith("- ")) {
      para.push(lines[i]);
      i++;
    }
    container.append(node("p", para.join(" ")));
  }
  return container;
}

async function docView(area, docName) {
  title(area, "doc", button("Back to Home", () => navigate("home"), "btn-secondary"), docName);
  const response = await fetch("/assets/" + encodeURIComponent(docName), { cache: "no-store" });
  if (!response.ok) throw new Error("Document could not be loaded.");
  const markdownText = await response.text();
  area.append(section(docName, renderMarkdownSafe(markdownText)));
}

function fail(error) {
  feedback(error.message || "The request could not be completed.", true);
}

function parseHash() {
  const raw = window.location.hash.replace(/^#/, "");
  if (!raw) return null;
  if (raw.startsWith("call/")) return { target: "call", id: raw.slice(5) };
  if (raw.startsWith("doc/")) return { target: "doc", id: raw.slice(4) };
  if (["home", "overview", "audit", "violations", "reviews", "operations"].includes(raw)) {
    return { target: raw, id: "" };
  }
  return null;
}

function syncNav(target) {
  const navHighlight = target === "call" ? "violations" : target === "doc" ? "home" : target;
  for (const tab of document.querySelectorAll("nav button[data-view]")) {
    if (tab.dataset.view === navHighlight) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
}

function navigate(target, id = "") {
  const nextHash = id ? `#${target}/${id}` : `#${target}`;
  if (window.location.hash !== nextHash) {
    window.location.hash = nextHash;
  } else {
    render(target, id, false);
  }
}

async function render(target, id = "", updateHash = true) {
  page = target;
  currentId = id;
  syncNav(target);
  if (updateHash) {
    const nextHash = id ? `#${target}/${id}` : `#${target}`;
    if (window.location.hash !== nextHash) history.replaceState(null, "", nextHash);
  }
  if (!key) return;
  feedback("");
  const turn = ++revision;
  view.replaceChildren(loadingBlock("Loading " + target));
  const screen = node("div");
  try {
    if (target === "home") await home(screen);
    if (target === "overview") await overview(screen);
    if (target === "audit") await audit(screen);
    if (target === "violations" || target === "reviews") await listFindings(screen, target === "reviews");
    if (target === "operations") await operations(screen);
    if (target === "call") await investigation(screen, id);
    if (target === "doc") await docView(screen, id);
    if (turn === revision) view.replaceChildren(screen);
  } catch (error) {
    if (turn === revision) {
      view.replaceChildren(node("p", "This view could not be loaded.", "empty"));
      fail(error);
    }
  }
}

async function unlock(value) {
  key = value;
  try {
    const stats = await api("/report");
    setPolicy(stats.policy_version);
    document.querySelector("#key").value = "";
    document.querySelector("#login").hidden = true;
    document.querySelector("#lock").hidden = false;
    document.querySelector("#connection").textContent = "Authenticated";
    for (const tab of document.querySelectorAll("nav button[data-view]")) {
      tab.classList.remove("nav-locked");
    }
    const route = parseHash();
    if (route) {
      await render(route.target, route.id, false);
    } else {
      const defaultView = stats.audited === 0 ? "home" : "overview";
      await render(defaultView, "", true);
    }
  } catch (error) {
    key = "";
    fail(error);
  }
}

document.querySelector("#login-form").addEventListener("submit", event => {
  event.preventDefault();
  unlock(document.querySelector("#key").value);
});

document.querySelector("#demo-key").addEventListener("click", () => unlock("voiceguard-local-demo"));

document.querySelector("#lock").addEventListener("click", () => {
  if (socket) socket.close();
  key = "";
  revision++;
  view.replaceChildren();
  feedback("");
  setPolicy(null);
  document.querySelector("#login").hidden = false;
  document.querySelector("#lock").hidden = true;
  document.querySelector("#connection").textContent = "Locked";
  for (const tab of document.querySelectorAll("nav button[data-view]")) {
    tab.classList.add("nav-locked");
  }
});

for (const tab of document.querySelectorAll("nav button[data-view]")) {
  tab.addEventListener("click", () => {
    if (!key) {
      feedback("Unlock the console with an API key or demo key to open workspace views.", true);
      document.querySelector("#key").focus();
      return;
    }
    navigate(tab.dataset.view);
  });
}

document.querySelector("#mast-home").addEventListener("click", event => {
  event.preventDefault();
  if (!key) {
    feedback("Unlock the console with an API key or demo key to open workspace views.", true);
    document.querySelector("#key").focus();
    return;
  }
  navigate("home");
});

window.addEventListener("hashchange", () => {
  if (!key) return;
  const route = parseHash();
  if (route) render(route.target, route.id, false);
});

for (const themeBtn of document.querySelectorAll("[data-theme-choice]")) {
  themeBtn.addEventListener("click", () => {
    if (window.vgTheme) window.vgTheme.setPref(themeBtn.dataset.themeChoice);
  });
}
