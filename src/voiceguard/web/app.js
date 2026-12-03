"use strict";

const view = document.querySelector("#view");
const notice = document.querySelector("#feedback");
let key = "";
let page = "overview";
let revision = 0;
let socket = null;
const headings = {
  overview: ["Overview", "Audit activity, policy results and reviews."],
  audit: ["Audit workspace", "Audit a transcript file or follow a live call."],
  violations: ["Violations explorer", "Filter policy findings and open the underlying call."],
  reviews: ["Review queue", "Record reviewer decisions and inspect their history."],
  operations: ["Evaluation & operations", "Measured model quality, service telemetry and policy drift."],
  call: ["Call investigation", "Review the masked conversation and its audit trail."]
};

function node(tag, value, cls) {
  const element = document.createElement(tag);
  if (value !== undefined && value !== null) element.textContent = String(value);
  if (cls) element.className = cls;
  return element;
}
function add(parent, ...items) { items.forEach(x => parent.append(x)); return parent; }
function section(title, ...items) { return add(node("section", null, "panel"), node("h2", title), ...items); }
function button(title, action, cls) {
  const output = node("button", title, cls);
  output.type = "button";
  output.addEventListener("click", action);
  return output;
}
function badge(value) {
  const element = node("span", value, "badge");
  element.dataset.status = value;
  return element;
}
function feedback(message, error = false) {
  notice.textContent = message;
  notice.hidden = !message;
  notice.classList.toggle("error", error);
}
function formatDate(value) {
  return value ? new Date(typeof value === "number" ? value * 1000 : value).toLocaleString() : "—";
}
function amount(value, digits = 0) {
  return Number.isFinite(value) ? Number(value).toLocaleString(undefined, {maximumFractionDigits: digits}) : "—";
}
async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-API-Key", key);
  const response = await fetch(path, {...options, headers, cache: "no-store"});
  const data = await response.json();
  if (!response.ok && !data.rejected) {
    if (response.status === 401) throw new Error("Invalid API key. Unlock the workspace again.");
    const detail = typeof data.detail === "string" ? data.detail.replaceAll("_", " ") : "request could not be completed";
    throw new Error(detail + ".");
  }
  return data;
}
function post(path, data) { return api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)}); }
function title(area, name, extra) {
  const [heading, description] = headings[name];
  const text = add(node("div"), node("h1", heading), node("p", description, "muted"));
  const panel = add(node("header", null, "view-heading"), text);
  if (extra) panel.append(extra);
  area.append(panel);
}
function table(titles, rows, empty) {
  if (!rows.length) return node("p", empty || "No records yet.", "empty");
  const header = add(node("thead"), add(node("tr"), ...titles.map(text => node("th", text))));
  const body = add(node("tbody"), ...rows.map(row => add(node("tr"), ...row.map(value => {
    const cell = node("td");
    return add(cell, value instanceof Node ? value : document.createTextNode(String(value)));
  }))));
  return add(node("div", null, "table-wrap"), add(node("table"), header, body));
}
function statList(items) {
  return add(node("div", null, "compact"), ...items.map(([name, value]) =>
    add(node("div"), node("span", name), node("strong", value))));
}

function setPolicy(fingerprint) {
  const chip = document.querySelector("#policy-chip");
  chip.textContent = fingerprint ? "Policy " + fingerprint.slice(0, 10) : "";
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
  if (item.sources.includes("tier1")) return "A contextual prediction was recorded. Compare it with the retained evidence before making a decision.";
  return "Use the evidence reason and policy version to verify this finding.";
}

function displayCall(item) {
  return button(item.id.slice(0, 12), () => render("call", item.id), "click");
}

async function overview(area) {
  title(area, "overview", button("Open audit workspace", () => render("audit"), "primary"));
  const [stats, calls] = await Promise.all([api("/report"), api("/calls?limit=8")]);
  setPolicy(stats.policy_version);
  const metrics = [
    ["Audited calls", amount(stats.audited)], ["Violation rate", amount(stats.violation_rate * 100, 1) + "%"],
    ["Critical findings", amount(stats.critical_findings)], ["Incomplete audits", amount(stats.incomplete)],
    ["Review backlog", amount(stats.review_backlog)]
  ];
  const strip = add(node("section", null, "metric-strip"), ...metrics.map(([label, value]) =>
    add(node("div", null, "metric"), node("strong", value), node("span", label))));
  const chart = node("div");
  const max = Math.max(1, ...stats.rules.map(row => row.count));
  for (const item of stats.rules.slice(0, 7)) {
    const bar = node("progress");
    bar.max = max;
    bar.value = item.count;
    bar.setAttribute("aria-label", item.rule + " " + item.count + " findings");
    chart.append(add(node("div", null, "bar-row"), node("span", item.rule), bar, node("span", item.count)));
  }
  if (!chart.children.length) chart.append(node("p", "Rule activity appears once calls have been audited.", "empty"));
  const health = statList([
    ["Calls in last minute", stats.calls_last_minute],
    ["Audit p95", stats.latency_samples ? amount(stats.latency_ms.p95, 1) + " ms" : "—"],
    ["Buffered events", stats.queue_depth], ["Dead-lettered jobs", stats.counters.dead_lettered],
    ["Drift", stats.drift.status.replaceAll("_", " ")]
  ]);
  area.append(strip, add(node("div", null, "split"), section("Findings by rule", chart), section("Processing", health)),
    section("Recent calls", table(["Call", "Outcome", "Risk", "Evidence", "Completed"],
      calls.items.map(item => [displayCall(item), badge(item.status), amount(item.risk, 1), item.findings, formatDate(item.completed_at)]),
      "No calls yet. Run an audit to populate this view.")));
}

function streamExchange(channel, data) {
  return new Promise((resolve, reject) => {
    const onClose = () => reject(new Error("Stream closed before acknowledgement."));
    channel.addEventListener("close", onClose, {once: true});
    channel.addEventListener("message", event => {
      channel.removeEventListener("close", onClose);
      const answer = JSON.parse(event.data);
      if (answer.error) reject(new Error(answer.error.replaceAll("_", " ") + "."));
      else resolve(answer);
    }, {once: true});
    channel.send(JSON.stringify(data));
  });
}
function openSocket() {
  const url = new URL("/ws/stream", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return new Promise((resolve, reject) => {
    socket = new WebSocket(url, ["voiceguard.v1", "key." + key]);
    socket.addEventListener("open", () => resolve(socket), {once: true});
    socket.addEventListener("error", () => reject(new Error("Unable to open the authorized stream.")), {once: true});
  });
}

async function audit(area) {
  title(area, "audit");
  const selection = node("input", null, "file");
  selection.type = "file"; selection.id = "file"; selection.accept = ".json,.jsonl,.csv";
  const fileLabel = node("label", "Transcript file"); fileLabel.htmlFor = "file";
  const output = node("div");
  const progress = node("progress", null, "upload-progress");
  progress.setAttribute("aria-label", "Audit progress"); progress.hidden = true;
  let busy = false;
  async function execute(fn) {
    if (busy) return;
    feedback("");
    busy = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    output.replaceChildren(node("p", "Audit in progress…", "muted"));
    try { await fn(); } catch (error) { feedback(error.message, true); output.replaceChildren(); }
    finally { busy = false; progress.hidden = true; }
  }
  async function submit(blob, kind) {
    const response = await api("/ingest?format=" + kind, {method: "POST", body: blob});
    output.replaceChildren(section("Audit result",
      table(["Call", "Outcome", "Findings", "Audit"],
        response.items.map(item => [displayCall(item), badge(item.status), item.findings, item.complete ? "Complete" : "Incomplete"]),
        "No valid calls were accepted."),
      ...response.rejected.map(row => node("p", "Record " + row.record + " · " + row.code.replaceAll("_", " "), "muted"))));
    feedback(response.items.length ? "Audit results committed." : "Input errors recorded.", !response.items.length);
  }
  const upload = button("Audit file", () => execute(async () => {
    const file = selection.files[0];
    if (!file) throw new Error("Choose a transcript file.");
    const kind = file.name.split(".").at(-1).toLowerCase();
    if (!["json", "jsonl", "csv"].includes(kind)) throw new Error("Choose a JSON, JSONL, or CSV file.");
    await submit(file, kind);
  }), "primary");
  const sample = button("Audit sample call", () => execute(async () => {
    const dataset = await api("/sample");
    dataset.call_id = "demo-" + crypto.randomUUID();
    await submit(JSON.stringify(dataset), "json");
  }));
  const live = button("Run live simulation", () => execute(async () => {
    const fixture = await api("/sample");
    const id = crypto.randomUUID().replaceAll("-", "");
    const channel = await openSocket();
    try {
      await streamExchange(channel, {type: "start", stream: id, call_id: "live-" + id,
        account: fixture.account, agent_id: fixture.agent_id || "workbench",
        started_at: fixture.started_at, authority_complete: true});
      const order = [1, 0, ...fixture.events.slice(2).map((_, i) => i + 2)];
      for (let index = 0; index < order.length; index++) {
        const event = fixture.events[order[index]];
        const answer = await streamExchange(channel, {type: "event", stream: id, event: {kind: "turn", ...event}});
        progress.max = order.length;
        progress.value = index + 1;
        output.replaceChildren(section("Live audit", statList([["Watermark", answer.watermark],
          ["Buffered events", answer.buffered], ["Provisional status", answer.status]])));
        await new Promise(resolve => setTimeout(resolve, 180));
      }
      const receipt = await streamExchange(channel, {type: "finish", stream: id, watermark: fixture.events.length - 1});
      output.replaceChildren(section("Live audit committed", statList([["Outcome", receipt.result.status],
        ["Durable receipt", receipt.durable ? "Committed" : "Pending"]]), displayCall(receipt.result)));
      feedback("The streamed call is available for investigation.");
    } finally {
      channel.close(); socket = null;
    }
  }), "primary");
  area.append(add(node("div", null, "split wide"),
    section("Upload transcript", node("p", "JSON, JSONL and CSV. Uploads are assessed under the active policy.", "muted"),
      fileLabel, selection, add(node("div", null, "actions"), upload, sample)),
    section("Simulate a live call", node("p", "Follow the watermark as events arrive. The demonstration sends one event out of order.", "muted"), live)), progress, output);
}

function field(label, type, choices) {
  const control = node(choices ? "select" : "input");
  if (choices) for (const [value, display] of choices) {
    const option = node("option", display);
    option.value = value; control.append(option);
  }
  else control.type = type || "text";
  return [add(node("label", label, "field"), control), control];
}

async function listFindings(area, reviewing) {
  title(area, reviewing ? "reviews" : "violations");
  const stateChoices = [["", "All statuses"], ["open", "Open"], ["escalate", "Escalated"], ["confirm", "Confirmed"], ["dismiss", "Dismissed"]];
  const fields = {
    search: field("Search", "search"), rule: field("Rule ID"), agent: field("Agent"),
    severity: field("Severity", null, [["", "All severities"], ...["critical", "high", "medium", "low"].map(x => [x, x])]),
    status: field("Review status", null, stateChoices), since: field("From", "date"), until: field("To", "date")
  };
  if (reviewing) fields.status[1].value = "open";
  const form = add(node("form", null, "filters"), ...Object.values(fields).map(x => x[0]));
  const apply = node("button", "Apply filters"); apply.type = "submit";
  form.append(apply);
  const display = section(reviewing ? "Findings for review" : "Findings");
  area.append(form, display);
  let offset = 0;
  async function refresh() {
    const params = new URLSearchParams({limit: "15", offset: String(offset)});
    for (const [name, [, control]] of Object.entries(fields)) {
      if (!control.value.trim()) continue;
      let value = control.value.trim();
      if (name === "since" || name === "until") value = String(new Date(value +
        (name === "since" ? "T00:00:00" : "T23:59:59")).getTime() / 1000);
      params.set(name, value);
    }
    display.replaceChildren(node("h2", reviewing ? "Findings for review" : "Findings"), node("p", "Loading…", "empty"));
    const result = await api("/violations?" + params);
    const previous = button("Previous", () => { offset = Math.max(0, offset - 15); refresh().catch(fail); });
    const next = button("Next", () => { offset += 15; refresh().catch(fail); });
    previous.disabled = offset === 0; next.disabled = offset + 15 >= result.total;
    display.replaceChildren(node("h2", reviewing ? "Findings for review" : "Findings"),
      table(["Rule", "Severity", "Evidence", "Agent", "Review", "Completed", "Investigation"],
        result.items.map(item => [item.rule_id, badge(item.severity), item.evidence.reason.replaceAll("_", " "),
          item.agent, badge(item.review_status), formatDate(item.completed_at),
          button("Investigate", () => render("call", item.call_id), "click")]), "No findings match these filters."),
      add(node("div", null, "pagination"), previous,
        node("span", result.total ? (offset + 1) + "–" + Math.min(offset + 15, result.total) + " of " + result.total : "0 results"), next));
  }
  form.addEventListener("submit", event => { event.preventDefault(); offset = 0; refresh().catch(fail); });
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
    p.append(document.createTextNode(chars.slice(pos, start).join("")),
      node("mark", chars.slice(start, end).join("")));
    pos = end;
  }
  p.append(document.createTextNode(chars.slice(pos).join("")));
  return p;
}

async function investigation(area, id) {
  title(area, "call", button("Back to calls", () => render("overview")));
  const data = await api("/calls/" + id);
  const thread = node("div", null, "thread");
  for (const event of data.events) {
    const header = add(node("header"), node("strong", "#" + event.ordinal + " " + (event.role || event.kind)),
      node("span", formatDate(event.timestamp)));
    const message = event.kind === "turn" ? marked(event.text, event.highlights || []) :
      node("p", event.kind === "tool" ? event.tool + (event.has_idempotency_key ? " · keyed invocation" : " · no key recorded")
        : (event.action || "Authority event") + (event.granted === undefined ? "" : event.granted ? " · granted" : " · denied"));
    const turn = add(node("article", null, "turn " + (event.role || "")), header, message);
    if (event.audio) turn.append(node("span", "ASR confidence " + (event.audio.asr_confidence ?? "—") +
      " · silence " + (event.audio.silence_ms ?? "—") + " ms", "muted"));
    thread.append(turn);
  }
  if (!thread.children.length) thread.append(node("p", "This audit has no retained events.", "empty"));
  const findings = node("div");
  for (const item of data.findings) {
    const form = node("form");
    const note = node("textarea"); note.maxLength = 1000; note.setAttribute("aria-label", "Reviewer note for " + item.rule_id);
    note.placeholder = "Reviewer note";
    const [decisionLabel, decision] = field("Decision", null, [["confirm", "Confirm"], ["dismiss", "Dismiss"], ["escalate", "Escalate"]]);
    const submit = node("button", "Save review", "primary"); submit.type = "submit";
    form.append(note, add(node("div", null, "actions"), decisionLabel, submit));
    form.addEventListener("submit", async event => {
      event.preventDefault(); submit.disabled = true;
      try {
        const result = await post("/reviews", {finding: item.id, decision: decision.value, note: note.value});
        await render("call", id);
        feedback("Review saved as " + result.decision + ".");
      } catch (error) { fail(error); submit.disabled = false; }
    });
    findings.append(add(node("article", null, "finding"), add(node("div", null, "actions"),
      node("strong", item.rule_id), badge(item.severity)),
      node("p", (item.evidence.event_ref || "Call-level evidence") + " · " + item.evidence.reason.replaceAll("_", " ")),
      node("p", explainFinding(item), "muted"),
      node("p", item.sources.join(", ") + " · confidence " + amount(item.confidence * 100, 1) + "%", "muted"), form));
  }
  if (!findings.children.length) findings.append(node("p", "No findings were recorded.", "empty"));
  const history = table(["Reviewer", "Decision", "Note", "When"],
    data.review_history.map(row => [row.reviewer, badge(row.decision), row.note || "—", formatDate(row.created_at)]), "No reviews yet.");
  const traces = table(["Event", "Rule", "State change"], data.monitor_transitions.map(row =>
    [row.event, row.rule, row.prior.join(" / ") + " → " + row.next.join(" / ")]),
    "No monitor transitions were retained for this call.");
  const replayPolicy = node("textarea"); replayPolicy.placeholder = "Optional replacement policy JSON";
  replayPolicy.setAttribute("aria-label", "Replacement policy JSON");
  const replayBox = node("div");
  function showReplays(items) {
    replayBox.replaceChildren(table(["Policy", "Status", "Added", "Cleared", "Unavailable"],
      items.map(row => [row.policy_version.slice(0, 10), badge(row.status), row.added.join(", ") || "—",
        row.removed_from_evaluated_checks.join(", ") || "—", row.unavailable.length]), "No replay comparisons yet."));
  }
  showReplays(data.replays);
  const runReplay = button("Replay retained evidence", async () => {
    runReplay.disabled = true;
    try { const payload = {call_id: id};
      if (replayPolicy.value.trim()) payload.policy = JSON.parse(replayPolicy.value);
      const response = await post("/replays", payload);
      showReplays([response, ...data.replays.filter(r => r.id !== response.id)]);
      feedback("Replay committed. " + response.unavailable.length + " checks require unavailable evidence.");
    } catch (error) { fail(error); } finally { runReplay.disabled = false; }
  });
  const summary = statList([["Outcome", data.status], ["Risk", amount(data.risk, 2)],
    ["Evidence", data.complete ? "Complete" : "Incomplete"], ["Agent", data.agent],
    ["Policy", data.policy_version.slice(0, 12)], ["Model", data.model_version?.slice(0, 12) || "Tier 0"]]);
  const weights = {low: .1, medium: .25, high: .5, critical: .8};
  const contributions = new Map();
  for (const item of data.findings) contributions.set(item.category,
    Math.max(contributions.get(item.category) || 0, weights[item.severity] * item.confidence));
  const breakdown = statList([...contributions].map(([label, weight]) => [label, amount(weight * 100, 1) + "%"]));
  area.append(add(node("div", null, "split"), section("Redacted conversation", thread),
    add(node("div"), section("Audit summary", summary, ...data.issues.map(issue => node("p", issue.reason.replaceAll("_", " "), "muted"))),
      section("Risk contributions", breakdown), section("Evidence and review", findings))),
    section("Review history", history), section("Monitor transitions", traces), section("Policy replay",
      node("p", "Replay uses retained metadata. Checks requiring original speech or tool arguments are listed as unavailable.", "muted"),
      add(node("div", null, "actions"), replayPolicy, runReplay), replayBox));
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
  const measurements = load ? Object.entries(load).filter(([, obj]) => obj && Number.isFinite(obj.turns_per_s)).
    map(([key, obj]) => [key.replaceAll("_", " "), amount(obj.turns_per_s, 2),
      amount(obj.p99_ms ?? obj.commit_latency_ms?.p99, 1), obj.failures ?? obj.attempts_failed ?? 0]) :
    [["Phase 2 average", amount(oldLoad?.hybrid_average?.turns_per_s, 2), amount(oldLoad?.hybrid_average?.commit_latency_ms?.p99, 1), "—"],
      ["Phase 2 peak", amount(oldLoad?.hybrid_process_peak?.turns_per_s, 2), amount(oldLoad?.hybrid_process_peak?.commit_latency_ms?.p99, 1), "—"]];
  const drift = info.drift;
  area.append(section("Benchmark runs", table(["Scenario", "Turns / sec", "p99 (ms)", "Failures"], measurements)),
    section("Held-out ML evaluation", table(["Category", "F1", "Baseline F1", "FP", "FN", "ECE"],
      Object.entries(scores).map(([category, row]) => [category, amount(row.f1, 3),
        amount(baselineScores?.[category]?.f1, 3), row.fp, row.fn, amount(row.ece, 3)]))),
    section("Drift & queue", statList([["Status", drift.status.replaceAll("_", " ")], ["Baseline samples", drift.baseline_count],
      ["Current samples", drift.current_count], ["PSI", amount(drift.psi, 3)], ["KS", amount(drift.ks, 3)],
      ["Buffered events", info.queue_depth], ["Pending jobs", info.counters.pending], ["DLQ", info.counters.dead_lettered]]),
      ...drift.alerts.map(item => node("p", item, "muted")),
      table(["Rule", "Baseline rate", "Current rate", "Change"], (drift.rules || []).map(rule =>
        [rule.rule, amount(rule.baseline, 3), amount(rule.current, 3), amount(rule.delta, 3)]), "Rule drift is displayed after the minimum sample count.")));
}

function fail(error) { feedback(error.message || "The request could not be completed.", true); }
async function render(target, id) {
  page = target;
  for (const tab of document.querySelectorAll("nav button")) {
    if (tab.dataset.view === target) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  if (!key) return;
  feedback("");
  const turn = ++revision;
  view.replaceChildren(node("p", "Loading workspace…", "empty"));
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
  } catch (error) { key = ""; fail(error); }
}
document.querySelector("#login-form").addEventListener("submit", event => {
  event.preventDefault(); unlock(document.querySelector("#key").value);
});
document.querySelector("#demo-key").addEventListener("click", () => unlock("voiceguard-local-demo"));
document.querySelector("#lock").addEventListener("click", () => {
  if (socket) socket.close();
  key = ""; revision++; view.replaceChildren(); feedback(""); setPolicy(null);
  document.querySelector("#login").hidden = false;
  document.querySelector("#lock").hidden = true;
  document.querySelector("#connection").textContent = "Locked";
});
for (const tab of document.querySelectorAll("nav button")) tab.addEventListener("click", () => {
  if (!key) { document.querySelector("#key").focus(); return; }
  render(tab.dataset.view);
});
