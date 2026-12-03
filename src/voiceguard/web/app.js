"use strict";

const view = document.querySelector("#view");
const notice = document.querySelector("#feedback");
const _svgProbe = document.createElement("template");
_svgProbe.innerHTML = "<svg></svg>";
const SVG_NS = _svgProbe.content.firstChild.namespaceURI;

let key = "";
let page = "overview";
let revision = 0;
let socket = null;

const headings = {
  overview: ["Overview", "Audit throughput, policy verdicts, and review queue posture."],
  audit: ["Audit workspace", "Submit transcript batches or follow a live ordered stream."],
  violations: ["Violations ledger", "Filter deterministic and contextual findings across audited calls."],
  reviews: ["Review queue", "Inspect open and escalated findings and record reviewer decisions."],
  operations: ["Evaluation & operations", "Held-out model quality, paced throughput, and score drift."],
  call: ["Call investigation", "Inspect masked turns, evidence spans, monitor transitions, and replay checks."]
};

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
  return add(node("section", null, "panel"), node("h2", titleText), ...items);
}

function button(titleText, action, cls = "btn-secondary") {
  const output = node("button", titleText, cls);
  output.type = "button";
  output.addEventListener("click", action);
  return output;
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
  const spec = BADGE_SPEC[value] || { glyph: "info", tone: "info", label: String(value).toUpperCase().replaceAll("_", " ") };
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

function title(area, name, extra) {
  const [heading, description] = headings[name];
  const text = add(node("div"), node("h1", heading), node("p", description, "muted"));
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

function table(titles, rows, empty, sortable = null) {
  if (!rows.length) return node("p", empty || "No records recorded.", "empty");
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
    headerRow.replaceChildren(...titles.map((labelText, idx) => {
      const th = node("th");
      if (sortable && sortable.keys[idx]) {
        const btn = node("button", null, "th-sort");
        btn.type = "button";
        btn.append(document.createTextNode(labelText));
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
        th.textContent = labelText;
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
    ...items.map(([name, value]) =>
      add(node("div", null, "compact-row"), node("span", name), node("strong", String(value)))
    )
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
  return button(item.id.slice(0, 12), () => render("call", item.id), "click-link");
}

function svgRuleBarChart(rules) {
  const items = rules.slice(0, 8);
  if (!items.length) {
    return node("p", "Rule counts appear once calls have been audited.", "empty");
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

    const bar = svgEl("rect", {
      x: labelW,
      y: y + 4,
      width: barW.toFixed(1),
      height: barH,
      class: "chart-bar"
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

function svgRiskSparkline(callsList) {
  if (!callsList || callsList.length < 2) return null;
  const ordered = [...callsList].reverse();
  const values = ordered.map(c => Number.isFinite(c.risk) ? c.risk : 0);
  const width = 360;
  const height = 74;
  const padL = 28;
  const padR = 8;
  const padT = 8;
  const padB = 16;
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
  maxTick.textContent = `p50 tick / p99 cap (max ${amount(maxMs, 0)} ms)`;
  svg.append(zeroTick, maxTick);

  return add(node("div", null, "chart-box"), svg);
}

function kpiTile(labelText, valueText, deltaText, criticalAlert = false) {
  const tile = node("div", null, criticalAlert ? "kpi-tile alert-critical" : "kpi-tile");
  tile.append(
    node("span", labelText, "kpi-label"),
    node("strong", valueText, "kpi-value"),
    node("span", deltaText, "kpi-delta")
  );
  return tile;
}

async function overview(area) {
  title(area, "overview", button("Open audit workspace", () => render("audit"), "btn-primary"));
  const [stats, calls] = await Promise.all([api("/report"), api("/calls?limit=16")]);
  setPolicy(stats.policy_version);

  const outcomes = stats.outcomes || {};
  const flaggedCount = (outcomes.VIOLATION || 0) + (outcomes.CRITICAL || 0);
  const strip = add(
    node("section", null, "kpi-strip"),
    kpiTile("Audited calls", amount(stats.audited), `${amount(stats.counters.pending)} pending · ${amount(stats.calls_last_minute)}/min`),
    kpiTile("Violation rate", amount(stats.violation_rate * 100, 1) + "%", `${amount(flaggedCount)} flagged / ${amount(stats.audited)} total`),
    kpiTile("Critical findings", amount(stats.critical_findings), `${amount(outcomes.CRITICAL || 0)} critical calls`, stats.critical_findings > 0),
    kpiTile("Incomplete audits", amount(stats.incomplete), "fail-closed signal", stats.incomplete > 0),
    kpiTile("Review backlog", amount(stats.review_backlog), "open or escalated")
  );

  const ruleChart = svgRuleBarChart(stats.rules || []);
  const sparkline = svgRiskSparkline(calls.items || []);

  const healthItems = [
    ["Calls in last minute", amount(stats.calls_last_minute)],
    ["Audit p50 / p95", stats.latency_samples ? `${amount(stats.latency_ms.p50, 1)} / ${amount(stats.latency_ms.p95, 1)} ms` : "—"],
    ["Buffered events", amount(stats.queue_depth)],
    ["Dead-lettered jobs", amount(stats.counters.dead_lettered)],
    ["Drift status", stats.drift.status.replaceAll("_", " ")]
  ];
  const processingChildren = [statList(healthItems)];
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
      section("Ledger telemetry", ...processingChildren)
    ),
    section(
      "Recent calls",
      table(
        ["Call ID", "Outcome", "Risk", "Findings", "Audit", "Completed"],
        recentRows,
        "No calls audited yet. Run voiceguard run or upload a transcript file to populate the ledger.",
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

async function audit(area) {
  title(area, "audit");
  const selection = node("input", null, "file");
  selection.type = "file";
  selection.id = "file";
  selection.accept = ".json,.jsonl,.csv";
  const fileLabel = node("label", "Transcript file");
  fileLabel.htmlFor = "file";
  const output = node("div");
  const progress = node("progress", null, "upload-progress");
  progress.setAttribute("aria-label", "Audit progress");
  progress.hidden = true;
  let busy = false;

  async function execute(fn) {
    if (busy) return;
    feedback("");
    busy = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    output.replaceChildren(section("Execution status", loadingBlock("Executing deterministic audit")));
    try {
      await fn();
    } catch (error) {
      feedback(error.message, true);
      output.replaceChildren();
    } finally {
      busy = false;
      progress.hidden = true;
    }
  }

  async function submit(blob, kind) {
    const response = await api("/ingest?format=" + kind, { method: "POST", body: blob });
    output.replaceChildren(
      section(
        "Audit result",
        table(
          ["Call ID", "Outcome", "Findings", "Audit"],
          response.items.map(item => [
            displayCall(item),
            badge(item.status),
            item.findings,
            item.complete ? "COMPLETE" : "INCOMPLETE"
          ]),
          "No valid calls were accepted."
        ),
        ...response.rejected.map(row => node("p", "Record " + row.record + " · " + row.code.replaceAll("_", " "), "muted"))
      )
    );
    feedback(response.items.length ? "Audit results committed to ledger." : "Input validation errors recorded.", !response.items.length);
  }

  const upload = button("Audit file", () => execute(async () => {
    const file = selection.files[0];
    if (!file) throw new Error("Choose a transcript file.");
    const kind = file.name.split(".").at(-1).toLowerCase();
    if (!["json", "jsonl", "csv"].includes(kind)) throw new Error("Choose a JSON, JSONL, or CSV file.");
    await submit(file, kind);
  }), "btn-primary");

  const sample = button("Audit sample call", () => execute(async () => {
    const dataset = await api("/sample");
    dataset.call_id = "demo-" + crypto.randomUUID();
    await submit(JSON.stringify(dataset), "json");
  }), "btn-secondary");

  const live = button("Run live simulation", () => execute(async () => {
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
          section(
            "Live audit stream",
            statList([
              ["Watermark", answer.watermark],
              ["Buffered events", answer.buffered],
              ["Provisional status", answer.status]
            ])
          )
        );
        await new Promise(resolve => setTimeout(resolve, 180));
      }
      const receipt = await streamExchange(channel, { type: "finish", stream: id, watermark: fixture.events.length - 1 });
      output.replaceChildren(
        section(
          "Live audit committed",
          statList([
            ["Outcome", receipt.result.status],
            ["Durable receipt", receipt.durable ? "Committed" : "Pending"]
          ]),
          node("div", null, "actions")
        )
      );
      output.querySelector(".actions").append(displayCall(receipt.result));
      feedback("Streamed call committed and available for investigation.");
    } finally {
      channel.close();
      socket = null;
    }
  }), "btn-primary");

  area.append(
    add(
      node("div", null, "split wide"),
      section(
        "Batch transcript upload",
        node("p", "Accepts JSON, JSONL, and CSV files assessed under the active policy SHA-256.", "muted"),
        fileLabel,
        selection,
        add(node("div", null, "actions"), upload, sample)
      ),
      section(
        "Live ordered stream",
        node("p", "Observe contiguous watermark advancement and reorder buffering over WebSocket.", "muted"),
        live
      )
    ),
    progress,
    output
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
    ["", "All statuses"],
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
  if (reviewing) fields.status[1].value = "open";

  const form = add(node("form", null, "filters"), ...Object.values(fields).map(x => x[0]));
  const apply = node("button", "Apply filters", "btn-primary");
  apply.type = "submit";
  const reset = button("Reset", () => {
    for (const [name, [, ctrl]] of Object.entries(fields)) {
      ctrl.value = reviewing && name === "status" ? "open" : "";
    }
    offset = 0;
    refresh().catch(fail);
  }, "btn-secondary");
  form.append(add(node("div", null, "actions"), apply, reset));

  const display = section(reviewing ? "Findings awaiting review" : "Recorded findings");
  area.append(form, display);
  let offset = 0;

  async function refresh() {
    const params = new URLSearchParams({ limit: "15", offset: String(offset) });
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
      item.evidence.reason.replaceAll("_", " "),
      item.agent,
      badge(item.review_status),
      formatDate(item.completed_at),
      button("Investigate", () => render("call", item.call_id), "click-link")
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
        ["Rule ID", "Severity", "Evidence", "Agent", "Review", "Completed", "Call"],
        rows,
        "No findings match the active filter parameters.",
        sortableFindings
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
  title(area, "call", button("Back to overview", () => render("overview"), "btn-secondary"));
  const data = await api("/calls/" + id);
  const thread = node("div", null, "thread");
  for (const event of data.events) {
    const header = add(
      node("header"),
      node("strong", "#" + event.ordinal + " " + (event.role || event.kind)),
      node("span", formatDate(event.timestamp))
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

  const findings = node("div");
  for (const item of data.findings) {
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
        await render("call", id);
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
        add(node("div", null, "finding-head"), node("span", item.rule_id, "finding-rule"), badge(item.severity)),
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
    ["Outcome", data.status],
    ["Risk score", amount(data.risk, 2)],
    ["Completeness", data.complete ? "Complete" : "Incomplete"],
    ["Agent pseudonym", data.agent],
    ["Policy SHA-256", data.policy_version.slice(0, 12)],
    ["Model version", data.model_version ? data.model_version.slice(0, 12) : "Tier 0"]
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
  title(area, "operations");
  const info = await api("/report");
  const newest = info.artifacts.phase3_review;
  const legacy = info.artifacts.phase2_evaluation;
  const scores = newest?.ml?.candidate?.test || legacy?.model?.metrics?.test || {};
  const baselineScores = newest?.ml?.baseline?.test;
  const load = newest?.throughput;
  const oldLoad = info.artifacts.phase2_benchmark;

  const benchEntries = load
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
      table(
        ["Category", "F1", "Baseline F1", "FP", "FN", "ECE"],
        Object.entries(scores).map(([category, row]) => [
          category,
          amount(row.f1, 3),
          amount(baselineScores?.[category]?.f1, 3),
          row.fp,
          row.fn,
          amount(row.ece, 3)
        ]),
        "No evaluation artifact present."
      )
    ),
    section(
      "Drift & queue status",
      add(node("div", null, "actions"), badge(drift.status)),
      statList([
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

function fail(error) {
  feedback(error.message || "The request could not be completed.", true);
}

async function render(target, id) {
  page = target;
  for (const tab of document.querySelectorAll("nav button")) {
    if (tab.dataset.view === target) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  if (!key) return;
  feedback("");
  const turn = ++revision;
  view.replaceChildren(loadingBlock("Loading " + target));
  const screen = node("div");
  try {
    if (target === "overview") await overview(screen);
    if (target === "audit") await audit(screen);
    if (target === "violations" || target === "reviews") await listFindings(screen, target === "reviews");
    if (target === "operations") await operations(screen);
    if (target === "call") await investigation(screen, id);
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
    await render(page === "call" ? "overview" : page);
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
});

for (const tab of document.querySelectorAll("nav button")) {
  tab.addEventListener("click", () => {
    if (!key) {
      document.querySelector("#key").focus();
      return;
    }
    render(tab.dataset.view);
  });
}

for (const themeBtn of document.querySelectorAll("[data-theme-choice]")) {
  themeBtn.addEventListener("click", () => {
    if (window.vgTheme) window.vgTheme.setPref(themeBtn.dataset.themeChoice);
  });
}
