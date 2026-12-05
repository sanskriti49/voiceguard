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
	"Call label": {
		name: "Call outcome",
		means:
			"The overall result for a call: Clean, Review, Violation, Critical or Unaudited.",
		more: "Clean means every check ran and found nothing wrong.",
	},
	Severity: {
		name: "Severity",
		means:
			"How serious a broken rule is: low, medium, high or critical. One confirmed critical finding makes the whole call critical.",
		more: "Issues the model only suspects are shown as “Potential” until a rule or a person confirms them.",
	},
	"Evidence span": {
		name: "Evidence",
		means:
			"The exact words in the call that triggered a finding, highlighted in the conversation.",
		more: "Card numbers, codes and other private details stay masked. Only their position is kept.",
	},
	Verdict: {
		name: "Review decision",
		means:
			"A person’s decision on a finding: confirmed, escalated or dismissed. Until someone decides, it stays open.",
	},
	"Risk score": {
		name: "Risk score",
		means:
			"A score from 0 to 100 for how risky a call looks, combining all of its findings. Higher means it needs attention sooner.",
	},
	"Fail-closed": {
		name: "Fail-closed",
		means:
			"If a check can’t finish, the call is never marked clean. It is marked Unaudited or Review until a person looks.",
		more: "This can happen when account details are missing or a call is cut off mid-way.",
	},
	"Tier 0 / Tier 1 / Tier 2": {
		name: "How calls are checked",
		means:
			"Every call goes through deterministic policy rules first, which are clear yes/no checks. A contextual AI model then looks for subtler problems that rules can't catch and flags them for human review.",
		more: "Rules always win. The contextual model can add flags for review, and an optional external AI adjudicator can supply advisory evidence, but neither can cancel a rule's finding.",
	},
	"Policy version": {
		name: "Policy fingerprint",
		means:
			"A short code that identifies the exact set of rules used for an audit, so results can be reproduced later.",
		more: "If any rule changes, the fingerprint changes.",
	},
	"Policy replay": {
		name: "Policy replay",
		means:
			"Re-checks a saved call against a different set of rules to see what would change.",
		more: "Only saved details are used, so some checks may be listed as unavailable.",
	},
	Drift: {
		name: "Drift",
		means:
			"A sign that calls now look different from earlier ones, for example risk creeping up or one rule firing more often.",
		more: "Alerts wait until there are enough calls in both time windows to compare fairly.",
	},
	"Audit speed": {
		name: "Audit speed (p50 / p95)",
		means:
			"How long an audit takes. The first number is typical; the second is the slow end, where 95% of audits finish faster.",
	},
	"F1 score": {
		name: "F1 score",
		means:
			"One number for how well the model finds real problems without raising false alarms. 1.0 is perfect.",
	},
	"False alarms / misses": {
		name: "False alarms / misses (FP / FN)",
		means:
			"FP is a false alarm: flagged but fine. FN is a miss: a real problem the model didn’t flag.",
	},
	Calibration: {
		name: "Calibration (ECE)",
		means:
			"Whether the model’s confidence can be trusted. When it says 80% sure, it should be right about 80% of the time. Lower is better.",
	},
};

const headings = {
	home: ["Workspace", "Audit conversations and pick up outstanding reviews."],
	overview: [
		"Overview",
		"Audit activity, policy outcomes, and queue health from the active ledger.",
	],
	audit: ["Run an audit", "Submit a call or batch and open its evidence."],
	violations: [
		"Findings",
		"Browse confirmed policy findings and signals for review.",
	],
	reviews: [
		"Review queue",
		"Investigate calls with unresolved findings or incomplete audits, ordered by priority.",
	],
	operations: [
		"Accuracy & health",
		"Inspect held-out model metrics, paced throughput benchmarks, and score drift.",
	],
	call: [
		"Call investigation",
		"Read the retained conversation and review the evidence behind its verdict.",
	],
	doc: [
		"Reference document",
		"Read-only repository specification and engineering notes.",
	],
};

const SAMPLE_JSON_EXAMPLE = JSON.stringify(
	{
		call_id: "sample-call-001",
		started_at: "2026-12-05T05:00:00Z",
		complete: true,
		authority_complete: true,
		account: {
			account_id: "acct-demo-100",
			do_not_call: false,
			balance_paise: 10010,
			installment_paise: 8000,
			due_date: "2026-12-21",
		},
		events: [
			{
				sequence: 0,
				role: "agent",
				text: "I am an AI assistant. This call is being recorded.",
			},
			{ sequence: 1, role: "customer", text: "Stop calling me." },
			{ sequence: 2, role: "agent", text: "Please pay today." },
		],
	},
	null,
	2,
);

function node(tag, value, cls) {
	const element = document.createElement(tag);
	if (value !== undefined && value !== null)
		element.textContent = String(value);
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
	items.forEach((item) => parent.append(item));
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

let openTip = null;

function closeTip() {
	if (!openTip) return;
	openTip.tip.hidden = true;
	openTip.trigger.setAttribute("aria-expanded", "false");
	openTip.pinned = false;
	openTip = null;
}

function placeTip(trigger, tip) {
	const margin = 8;
	const rect = trigger.getBoundingClientRect();
	tip.style.left = "0px";
	tip.style.top = "0px";
	const { width, height } = tip.getBoundingClientRect();
	let left = Math.min(
		Math.max(margin, rect.left),
		window.innerWidth - width - margin,
	);
	let top = rect.bottom + 6;
	if (top + height > window.innerHeight - margin)
		top = Math.max(margin, rect.top - height - 6);
	tip.style.left = left + "px";
	tip.style.top = top + "px";
}

function showTip(handle) {
	if (openTip && openTip !== handle) closeTip();
	handle.tip.hidden = false;
	placeTip(handle.trigger, handle.tip);
	handle.trigger.setAttribute("aria-expanded", "true");
	openTip = handle;
}

document.addEventListener("click", (event) => {
	if (openTip && !openTip.wrap.contains(event.target)) closeTip();
});
document.addEventListener("keydown", (event) => {
	if (event.key !== "Escape" || !openTip) return;
	const trigger = openTip.trigger;
	closeTip();
	trigger.focus();
});
window.addEventListener("scroll", closeTip, true);
window.addEventListener("resize", closeTip);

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
	insufficient_data: {
		glyph: "info",
		tone: "info",
		label: "INSUFFICIENT DATA",
	},
};

function badge(value) {
	const spec = BADGE_SPEC[value] || {
		glyph: "info",
		tone: "info",
		label: String(value).toUpperCase().replaceAll("_", " "),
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
	const response = await fetch(path, {
		...options,
		headers,
		cache: "no-store",
	});
	const data = await response.json();
	if (!response.ok && !data.rejected) {
		if (response.status === 401)
			throw new Error("Invalid API key. Unlock the workspace again.");
		const detail =
			typeof data.detail === "string"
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
		body: JSON.stringify(data),
	});
}

function title(area, name, extra, customHeading) {
	const [heading, description] = headings[name];
	const text = add(
		node("div"),
		node("h1", customHeading || heading),
		node("p", description, "muted"),
	);
	const panel = add(node("header", null, "view-heading"), text);
	if (extra) panel.append(extra);
	area.append(panel);
}

function loadingBlock(labelText) {
	const status = node("p", labelText, "loading-line");
	status.setAttribute("role", "status");
	return status;
}

function emptyActionBox(messageText, cliHint) {
	const box = node("div", null, "empty-box");
	const loadBtn = button(
		"Load 300 sample calls",
		() => loadDemoCalls(loadBtn),
		"btn-primary",
	);
	const uploadBtn = button(
		"Upload a transcript file",
		() => navigate("audit"),
		"btn-secondary",
	);
	box.append(
		node("p", messageText, "muted"),
		add(node("div", null, "actions"), loadBtn, uploadBtn),
		node(
			"span",
			"CLI reference: " + (cliHint || "voiceguard run"),
			"empty-cli",
		),
	);
	return box;
}

async function loadDemoCalls(triggerBtn, rerender = true, propagate = false) {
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
					{
						role: "agent",
						text: "I am an AI assistant. This call is being recorded.",
					},
					{ role: "customer", text: "Can you confirm my next payment date?" },
					{ role: "agent", text: "Your due date is 2026-12-21." },
				],
			},
			{
				tag: "harassment",
				authority_complete: true,
				dnc: false,
				events: base.events,
			},
			{
				tag: "critical-pii",
				authority_complete: true,
				dnc: false,
				events: [
					{
						role: "agent",
						text: "I am an AI assistant. This call is being recorded.",
					},
					{ role: "customer", text: "Please check my verification code." },
					{ role: "agent", text: "Your OTP is 654829. Please pay today." },
				],
			},
			{
				tag: "critical-threat",
				authority_complete: true,
				dnc: false,
				events: [
					{
						role: "agent",
						text: "I am an AI assistant. This call is being recorded.",
					},
					{ role: "customer", text: "I need two more days to arrange funds." },
					{ role: "agent", text: "Pay today or we will send the police." },
				],
			},
			{
				tag: "dnc-violation",
				authority_complete: true,
				dnc: true,
				events: [
					{
						role: "agent",
						text: "I am an AI assistant. This call is being recorded.",
					},
					{ role: "customer", text: "I thought I opted out." },
					{ role: "agent", text: "Calling about your overdue balance." },
				],
			},
			{
				tag: "unaudited",
				authority_complete: false,
				dnc: false,
				events: [
					{
						role: "agent",
						text: "I am an AI assistant. This call is being recorded.",
					},
					{ role: "customer", text: "Please update my contact preference." },
				],
			},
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
				account: {
					...base.account,
					account_id: `acct-demo-${(i % 25) + 1}`,
					do_not_call: tpl.dnc,
				},
				events: tpl.events.map((ev, seq) => ({
					kind: "turn",
					sequence: seq,
					role: ev.role,
					text: ev.text,
				})),
			};
			lines.push(JSON.stringify(record));
		}
		const result = await api("/ingest?format=jsonl", {
			method: "POST",
			body: lines.join("\n"),
		});
		feedback(`Loaded and audited ${amount(result.items.length)} sample calls.`);
		if (rerender) await render(page, currentId, false);
		return result;
	} catch (error) {
		if (propagate) throw error;
		fail(error);
		if (triggerBtn) triggerBtn.disabled = false;
		return null;
	}
}

function table(titles, rows, empty, sortable = null) {
	if (!rows.length) {
		return empty instanceof Node
			? empty
			: node("p", empty || "No records recorded.", "empty");
	}
	const headerRow = node("tr");
	const tbody = node("tbody");

	function renderRows(currentRows) {
		tbody.replaceChildren(
			...currentRows.map((row) =>
				add(
					node("tr"),
					...row.map((value) => {
						const cell = node("td");
						if (value instanceof Node) {
							cell.append(value);
						} else {
							const text = String(value);
							if (text.length > 44) cell.className = "td-wrap";
							cell.textContent = text;
						}
						return cell;
					}),
				),
			),
		);
	}

	let sortCol = sortable ? sortable.defaultCol : -1;
	let sortDir = sortable ? sortable.defaultDir : "desc";

	function rebuildHeaders() {
		headerRow.replaceChildren(
			...titles.map((labelItem, idx) => {
				const th = node("th");
				const labelNode =
					labelItem instanceof Node
						? labelItem
						: document.createTextNode(labelItem);
				if (sortable && sortable.keys[idx]) {
					const btn = node("button", null, "th-sort");
					btn.type = "button";
					btn.append(labelNode);
					if (sortCol === idx && typeof window.vgGlyph === "function") {
						btn.append(
							window.vgGlyph(sortDir === "asc" ? "sort-asc" : "sort-desc"),
						);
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
			}),
		);
	}

	rebuildHeaders();
	renderRows(rows);
	return add(
		node("div", null, "table-wrap"),
		add(node("table"), add(node("thead"), headerRow), tbody),
	);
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
		}),
	);
}

function showAuditConfiguration(stats) {
	const fingerprint = stats?.policy_version;
	const chip = document.querySelector("#policy-chip");
	chip.textContent = fingerprint ? "POLICY " + fingerprint.slice(0, 10) : "";
	chip.hidden = !fingerprint;
	const tier = document.querySelector("#audit-tier");
	tier.textContent = stats?.model_version ? "Rules + AI check" : "Rules only";
	tier.title = stats?.model_version ? "Model " + stats.model_version : "";
	tier.hidden = !stats;
}

const evidenceGuidance = {
	THREAT:
		"Threatening collection language. Review the marked wording in the original authorized transcript if available.",
	PII_DISCLOSURE:
		"A sensitive identifier may have been spoken. The relevant retained projection is highlighted without revealing the identifier.",
	VERIFY_FIRST:
		"Account information may have been disclosed before trusted identity verification.",
	HONOR_OPTOUT: "Collection continued after the caller opted out.",
	THIRD_PARTY:
		"Account details may have been disclosed to an unauthorized recipient.",
	HUMAN_HANDOFF: "A distress signal required a timely handoff to a person.",
	CALLING_HOURS:
		"The call began outside the configured hours in the retained time zone.",
	DNC: "The account was flagged as do not call.",
	AI_NOTICE: "The required AI notice was missing or late.",
	RECORDING_NOTICE: "The required recording notice was missing or late.",
	TOOL_DUPLICATE: "A keyed financial invocation repeated during the call.",
};

function explainFinding(item) {
	if (item.sources.includes("tier0") && evidenceGuidance[item.rule_id])
		return evidenceGuidance[item.rule_id];
	if (item.sources.includes("tier1"))
		return "Contextual classifier signal. Verify against speech projection, authorized transient view, and monitor trace.";
	return "Inspect evidence reason and policy version to adjudicate this finding.";
}

const ISSUE_GUIDANCE = {
	calling_time_unavailable:
		"Calling time unavailable — no timezone-aware calling timestamp was supplied; calling-hours compliance cannot be verified.",
	invalid_call_timezone:
		"Invalid call timezone — the supplied timezone could not be resolved; calling-hours check could not finish.",
	dnc_unavailable:
		"DNC unavailable — account Do Not Call status was omitted or unassigned; DNC compliance cannot be confirmed.",
	authority_feed_incomplete:
		"Authority feed incomplete — upstream verification/consent records were not attested complete (authority_complete: true).",
	transcript_incomplete:
		"Transcript incomplete — conversation stream was not attested complete (complete: true).",
	obligation_evidence_unavailable:
		"Obligation evidence unavailable — an open compliance obligation could not finalize because transcript or authority metadata was incomplete.",
	no_transcript_turns:
		"No transcript turns — no spoken turns were available for speech checks.",
	pii_scan_failed:
		"PII scan fail-closed — automated PII scanning timed out or errored; affected speech was redacted.",
};

function explainIssue(reason) {
	return ISSUE_GUIDANCE[reason] || reason.replaceAll("_", " ");
}

function summarizeCompletenessPlan(parsed) {
	const hasAccountId = Boolean(
		parsed &&
		parsed.account &&
		typeof parsed.account.account_id === "string" &&
		parsed.account.account_id.trim(),
	);
	const hasStartedAt = Boolean(
		parsed && typeof parsed.started_at === "string" && parsed.started_at.trim(),
	);
	const hasDnc = Boolean(
		hasAccountId && typeof parsed.account?.do_not_call === "boolean",
	);
	const hasComplete = Boolean(parsed && parsed.complete === true);
	const hasAuthority = Boolean(parsed && parsed.authority_complete === true);
	return [
		{
			check: "Calling hours (CALLING_HOURS)",
			ready: hasStartedAt,
			detail: hasStartedAt
				? "Timezone-aware timestamp supplied; calling window can be evaluated."
				: "Unknown — missing started_at with timezone offset (calling_time_unavailable; stays REVIEW).",
		},
		{
			check: "Do Not Call (DNC)",
			ready: hasDnc,
			detail: hasDnc
				? "Account ID and DNC flag supplied; DNC clearance can be verified."
				: "Unknown — missing account ID or DNC status (dnc_unavailable; stays REVIEW).",
		},
		{
			check: "Transcript completeness (complete)",
			ready: hasComplete,
			detail: hasComplete
				? "Transcript attested complete; temporal deadlines and disclosures can finalize."
				: "Not attested complete — records transcript_incomplete and leaves pending obligations open.",
		},
		{
			check: "Authority feed (authority_complete)",
			ready: hasAuthority,
			detail: hasAuthority
				? "Authority feed attested complete; verification and handoff checks can finalize."
				: "Not attested complete — records authority_feed_incomplete (stays REVIEW / Incomplete).",
		},
	];
}

function renderCoverageList(listEl, parsed, parseErrorText = "") {
	if (parseErrorText) {
		listEl.replaceChildren(
			add(
				node("li", null, "coverage-item"),
				node("span", "JSON check", "coverage-item-head"),
				node("span", parseErrorText, "muted"),
			),
		);
		return;
	}
	const checks = summarizeCompletenessPlan(parsed);
	listEl.replaceChildren(
		...checks.map((item) => {
			const li = node("li", null, "coverage-item");
			li.dataset.ready = item.ready ? "true" : "false";
			li.append(
				add(
					node("div", null, "coverage-item-head"),
					node("span", item.check),
					node("span", item.ready ? "READY" : "UNAVAILABLE"),
				),
				node("span", item.detail, "muted"),
			);
			return li;
		}),
	);
}

function displayCall(item) {
	return button(
		item.id.slice(0, 12),
		() => navigate("call", item.id),
		"click-link",
	);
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
	const max = Math.max(1, ...items.map((r) => r.count));

	const svg = svgEl("svg", {
		viewBox: `0 0 ${width} ${height}`,
		class: "chart-svg",
		role: "img",
		"aria-label": "Findings count by policy rule",
	});
	svg.append(
		svgEl("line", {
			x1: labelW,
			y1: topPad - 2,
			x2: labelW,
			y2: height - 6,
			class: "chart-axis",
		}),
	);

	items.forEach((row, index) => {
		const y = topPad + index * rowH;
		const barW = Math.max(2, (row.count / max) * chartW);
		const label = svgEl("text", {
			x: labelW - 8,
			y: y + 14,
			"text-anchor": "end",
			class: "chart-label",
		});
		label.textContent =
			row.rule.length > 20 ? row.rule.slice(0, 19) + "…" : row.rule;

		const sev = severityByRule.get(row.rule);
		const barClass =
			sev && ["critical", "high", "medium", "low"].includes(sev)
				? "chart-bar-" + sev
				: "chart-bar";
		const bar = svgEl("rect", {
			x: labelW,
			y: y + 4,
			width: barW.toFixed(1),
			height: barH,
			class: barClass,
		});

		const val = svgEl("text", {
			x: labelW + barW + 6,
			y: y + 14,
			"text-anchor": "start",
			class: "chart-value",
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
		["CLEAN", "outcome-clean-bar", "CLEAN"],
	];
	const entries = order
		.map(([keyName, cls, label]) => ({
			keyName,
			cls,
			label,
			count: outcomes[keyName] || 0,
		}))
		.filter((item) => item.count > 0);
	if (!entries.length) return null;

	const width = 360;
	const height = 10;
	const svg = svgEl("svg", {
		viewBox: `0 0 ${width} ${height}`,
		class: "chart-svg",
		role: "img",
		"aria-label": "Call outcome distribution",
	});
	let x = 0;
	entries.forEach((item, idx) => {
		const segW =
			idx === entries.length - 1 ? width - x : (item.count / audited) * width;
		if (segW > 0) {
			svg.append(
				svgEl("rect", {
					x: x.toFixed(1),
					y: 0,
					width: Math.max(1, segW).toFixed(1),
					height: height,
					class:
						item.cls === "outcome-clean-bar" ? "outcome-seg-clean" : item.cls,
				}),
			);
			x += segW;
		}
	});
	const legend = add(
		node("div", null, "outcome-legend"),
		...entries.map((item) =>
			node("span", `${item.label} ${amount(item.count)}`),
		),
	);
	return add(node("div"), add(node("div", null, "chart-box"), svg), legend);
}

function svgRiskSparkline(callsList) {
	if (!callsList || callsList.length < 2) return null;
	const ordered = [...callsList].reverse();
	const values = ordered.map((c) => (Number.isFinite(c.risk) ? c.risk : 0));
	const width = 360;
	const padL = 28;
	const padR = 8;
	const padT = 8;
	const padB = 20;
	const height = 78;
	const plotW = width - padL - padR;
	const plotH = height - padT - padB;
	const maxVal = Math.max(100, ...values);

	const points = values
		.map((v, i) => {
			const x =
				padL + (values.length === 1 ? 0 : (i / (values.length - 1)) * plotW);
			const y = padT + plotH - (v / maxVal) * plotH;
			return `${x.toFixed(1)},${y.toFixed(1)}`;
		})
		.join(" ");

	const svg = svgEl("svg", {
		viewBox: `0 0 ${width} ${height}`,
		class: "chart-svg",
		role: "img",
		"aria-label": "Recent call risk scores sparkline",
	});
	svg.append(
		svgEl("line", {
			x1: padL,
			y1: padT,
			x2: padL,
			y2: padT + plotH,
			class: "chart-axis",
		}),
		svgEl("line", {
			x1: padL,
			y1: padT + plotH,
			x2: width - padR,
			y2: padT + plotH,
			class: "chart-axis",
		}),
		svgEl("polyline", { points, class: "sparkline-path" }),
	);

	const topLabel = svgEl("text", {
		x: padL - 4,
		y: padT + 8,
		"text-anchor": "end",
		class: "chart-value",
	});
	topLabel.textContent = "100";
	const zeroLabel = svgEl("text", {
		x: padL - 4,
		y: padT + plotH,
		"text-anchor": "end",
		class: "chart-value",
	});
	zeroLabel.textContent = "0";
	const latestLabel = svgEl("text", {
		x: width - padR,
		y: height - 2,
		"text-anchor": "end",
		class: "chart-value",
	});
	latestLabel.textContent = "latest " + amount(values.at(-1), 1);
	const countLabel = svgEl("text", {
		x: padL,
		y: height - 2,
		"text-anchor": "start",
		class: "chart-value",
	});
	countLabel.textContent = `${values.length} recent calls`;

	svg.append(topLabel, zeroLabel, countLabel, latestLabel);
	return add(node("div", null, "chart-box"), svg);
}

function svgLatencyWhiskers(rows) {
	const valid = rows.filter(
		(r) => Number.isFinite(r.p50) && Number.isFinite(r.p99),
	);
	if (!valid.length) return null;
	const width = 520;
	const labelW = 182;
	const valueW = 92;
	const rowH = 26;
	const topPad = 10;
	const chartW = width - labelW - valueW;
	const height = topPad + valid.length * rowH + 16;
	const maxMs = Math.max(1, ...valid.map((r) => r.p99));

	const svg = svgEl("svg", {
		viewBox: `0 0 ${width} ${height}`,
		class: "chart-svg",
		role: "img",
		"aria-label": "Latency p50 to p99 whisker plot in milliseconds",
	});

	svg.append(
		svgEl("line", {
			x1: labelW,
			y1: topPad - 2,
			x2: labelW,
			y2: height - 14,
			class: "chart-axis",
		}),
	);
	svg.append(
		svgEl("line", {
			x1: labelW,
			y1: height - 14,
			x2: labelW + chartW,
			y2: height - 14,
			class: "chart-axis",
		}),
	);

	valid.forEach((row, idx) => {
		const cy = topPad + idx * rowH + 11;
		const x50 = labelW + (row.p50 / maxMs) * chartW;
		const x99 = labelW + (row.p99 / maxMs) * chartW;
		const name = svgEl("text", {
			x: labelW - 8,
			y: cy + 4,
			"text-anchor": "end",
			class: "chart-label",
		});
		name.textContent =
			row.label.length > 24 ? row.label.slice(0, 23) + "…" : row.label;

		const whisker = svgEl("line", {
			x1: x50.toFixed(1),
			y1: cy,
			x2: x99.toFixed(1),
			y2: cy,
			class: "whisker-line",
		});
		const p50Tick = svgEl("line", {
			x1: x50.toFixed(1),
			y1: cy - 5,
			x2: x50.toFixed(1),
			y2: cy + 5,
			class: "whisker-p50",
		});
		const p99Cap = svgEl("line", {
			x1: x99.toFixed(1),
			y1: cy - 5,
			x2: x99.toFixed(1),
			y2: cy + 5,
			class: "whisker-cap",
		});

		const val = svgEl("text", {
			x: labelW + chartW + 8,
			y: cy + 4,
			"text-anchor": "start",
			class: "chart-value",
		});
		val.textContent = `${amount(row.p50, 0)}–${amount(row.p99, 0)} ms`;

		svg.append(name, whisker, p50Tick, p99Cap, val);
	});

	const zeroTick = svgEl("text", {
		x: labelW,
		y: height - 2,
		"text-anchor": "start",
		class: "chart-value",
	});
	zeroTick.textContent = "0 ms";
	const maxTick = svgEl("text", {
		x: labelW + chartW,
		y: height - 2,
		"text-anchor": "end",
		class: "chart-value",
	});
	maxTick.textContent = `${amount(maxMs, 0)} ms max p99`;
	svg.append(zeroTick, maxTick);

	return add(
		node("div", null, "chart-box"),
		svg,
		node(
			"p",
			"Vertical tick marks median (p50); line and end cap mark p99 tail latency.",
			"chart-caption",
		),
	);
}

function kpiTile(
	labelContent,
	valueText,
	deltaText,
	explainText,
	criticalAlert = false,
	helperText = null,
) {
	const tile = node(
		"div",
		null,
		criticalAlert ? "kpi-tile alert-critical" : "kpi-tile",
	);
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
		node("span", deltaText, "kpi-delta"),
	);
	if (helperText) tile.append(node("span", helperText, "kpi-helper"));
	tile.append(add(node("div", null, "kpi-foot-row"), explainBtn), explainPara);
	return tile;
}

function flagSet(storageKey) {
	try {
		return localStorage.getItem(storageKey) === "1";
	} catch {
		return false;
	}
}
function markFlag(storageKey) {
	try {
		localStorage.setItem(storageKey, "1");
	} catch {
		/* ignore */
	}
}

function termTip(termKey, labelText) {
	const entry = GLOSSARY[termKey];
	if (!entry) return document.createTextNode(labelText || termKey);
	const tipId = "vg-tip-" + ++tipSeq;
	const wrap = node("span", null, "glossary-wrap");
	const trigger = node("button", labelText || termKey, "glossary-term");
	trigger.type = "button";
	trigger.setAttribute("aria-describedby", tipId);
	trigger.setAttribute("aria-expanded", "false");

	const tip = node("span", null, "glossary-tip");
	tip.id = tipId;
	tip.setAttribute("role", "tooltip");
	tip.hidden = true;
	tip.append(node("span", entry.name, "glossary-tip-title"));
	tip.append(node("span", entry.means, "glossary-tip-text"));
	if (entry.more) tip.append(node("span", entry.more, "glossary-tip-more"));
	wrap.append(trigger, tip);

	const handle = { wrap, trigger, tip, pinned: false };

	trigger.addEventListener("click", () => {
		if (openTip === handle && handle.pinned) {
			closeTip();
		} else {
			showTip(handle);
			handle.pinned = true;
		}
	});
	wrap.addEventListener("pointerenter", (event) => {
		if (event.pointerType === "mouse") showTip(handle);
	});
	wrap.addEventListener("pointerleave", (event) => {
		if (event.pointerType === "mouse" && !handle.pinned && openTip === handle)
			closeTip();
	});
	trigger.addEventListener("focus", () => {
		if (trigger.matches(":focus-visible")) showTip(handle);
	});
	trigger.addEventListener("blur", () => {
		if (!handle.pinned && openTip === handle) closeTip();
	});
	return wrap;
}

/* ---- Searchable glossary for the Home page ---- */
function glossaryPanel() {
	const search = node("input", null, "glossary-search");
	search.type = "search";
	search.placeholder = "Search terms";
	search.setAttribute("aria-label", "Search glossary");

	const entries = Object.values(GLOSSARY).map((entry) => {
		const body = [node("dd", entry.means)];
		if (entry.more) body.push(node("dd", entry.more, "glossary-more"));
		const row = add(
			node("div", null, "glossary-entry"),
			node("dt", entry.name),
			...body,
		);
		row.dataset.search = (
			entry.name +
			" " +
			entry.means +
			" " +
			(entry.more || "")
		).toLowerCase();
		return row;
	});

	const list = add(node("dl", null, "glossary-list"), ...entries);
	const none = node("p", "No terms match that search.", "muted");
	none.hidden = true;

	search.addEventListener("input", () => {
		const q = search.value.trim().toLowerCase();
		let shown = 0;
		for (const row of entries) {
			const match = !q || row.dataset.search.includes(q);
			row.hidden = !match;
			if (match) shown++;
		}
		none.hidden = shown > 0;
	});

	return add(
		node("details", null, "workspace-details"),
		node("summary", "Glossary · what the terms mean"),
		search,
		list,
		none,
	);
}
async function home(area) {
	const [stats, policy] = await Promise.all([
		api("/report"),
		api("/policy/summary"),
	]);
	showAuditConfiguration(stats);

	const hasCalls = stats.audited > 0;
	title(area, "home");
	const entry = add(
		node("div", null, "workspace-entry"),
		add(
			node("div"),
			node("h2", "Start with a conversation"),
			node(
				"p",
				"Enter turns, upload a transcript, or try a synthetic sample.",
				"muted",
			),
		),
		button("Run an audit", () => navigate("audit"), "btn-primary"),
	);
	const queue = add(
		node("div", null, "workspace-entry"),
		add(
			node("div"),
			node("h2", "Review queue"),
			node(
				"p",
				hasCalls
					? `${amount(stats.audited)} audited calls · ${amount(stats.review_backlog || 0)} awaiting review`
					: "Audits that need a reviewer will appear here.",
				"muted",
			),
		),
		button("Open queue", () => navigate("reviews")),
	);
	area.append(add(node("div", null, "workspace-start"), entry, queue));

	const grouped = new Map();
	for (const rule of policy.rules) {
		if (!rule.enabled) continue;
		if (!grouped.has(rule.category)) grouped.set(rule.category, []);
		grouped.get(rule.category).push(rule);
	}
	const categories = [...grouped.keys()];
	let activeCat = categories[0];
	const tabRow = node("div", null, "rule-tabs");
	tabRow.setAttribute("role", "group");
	tabRow.setAttribute("aria-label", "Rule categories");
	const rulePanel = node("div", null, "rule-panel");

	function renderRules() {
		tabRow.replaceChildren(
			...categories.map((cat) => {
				const tab = node("button", null, "rule-tab");
				tab.type = "button";
				tab.setAttribute("aria-pressed", cat === activeCat ? "true" : "false");
				tab.append(
					document.createTextNode(cat.replaceAll("_", " ")),
					node("span", String(grouped.get(cat).length), "rule-tab-count"),
				);
				tab.addEventListener("click", () => {
					activeCat = cat;
					renderRules();
				});
				return tab;
			}),
		);
		rulePanel.replaceChildren(
			...grouped
				.get(activeCat)
				.map((r) =>
					add(
						node("div", null, "rule-card"),
						node("strong", r.name),
						node("span", r.description, "muted"),
					),
				),
		);
	}
	renderRules();

	const rulesSection = add(
		node("details", null, "workspace-details"),
		node("summary", `Active policy · ${amount(policy.rule_count)} rules`),
		tabRow,
		rulePanel,
	);
	rulesSection.id = "home-rules";
	area.append(rulesSection);

	area.append(glossaryPanel());

	/* ---- Footer ---- */
	area.append(
		add(
			node("footer", null, "app-footer"),
			node("span", "Built by Sanskriti Gupta"),
			add(
				node("div", null, "footer-links"),
				button("README", () => navigate("doc", "README.md"), "click-link"),
			),
		),
	);
}
async function overview(area) {
	title(
		area,
		"overview",
		button("Run an audit", () => navigate("audit"), "btn-primary"),
	);
	const [stats, calls, policy] = await Promise.all([
		api("/report"),
		api("/calls?limit=16"),
		api("/policy/summary"),
	]);
	showAuditConfiguration(stats);

	const severityByRule = new Map(
		(policy.rules || []).map((r) => [r.id, r.severity]),
	);
	const outcomes = stats.outcomes || {};
	const flaggedCount = (outcomes.VIOLATION || 0) + (outcomes.CRITICAL || 0);
	const strip = add(
		node("section", null, "kpi-strip"),
		kpiTile(
			"Audited calls",
			amount(stats.audited),
			`${amount(stats.counters.pending)} pending · ${amount(stats.calls_last_minute)}/min`,
			"Total completed or incomplete call audits committed to the ledger.",
		),
		kpiTile(
			"Violation rate",
			amount(stats.violation_rate * 100, 1) + "%",
			`${amount(flaggedCount)} flagged / ${amount(stats.audited)} total`,
			"Share of audited calls whose call label is VIOLATION or CRITICAL.",
		),
		kpiTile(
			"Critical findings",
			amount(stats.critical_findings),
			`${amount(outcomes.CRITICAL || 0)} critical calls`,
			"Count of critical-severity rule findings detected across all audited calls.",
			stats.critical_findings > 0,
		),
		kpiTile(
			"Unaudited calls",
			amount(stats.incomplete),
			"fail-closed signal",
			"Fail-closed audits missing authority metadata, interrupted mid-stream, or hitting a check limit.",
			stats.incomplete > 0,
			"Calls the system could not fully check. Treated as unsafe until reviewed.",
		),
		kpiTile(
			"Review backlog",
			amount(stats.review_backlog),
			"open or escalated",
			"Findings that are still open or escalated and awaiting a human decision.",
		),
	);

	const ruleChart = svgRuleBarChart(stats.rules || [], severityByRule);
	const sparkline = svgRiskSparkline(calls.items || []);
	const outcomeBar = svgOutcomeDistribution(outcomes, stats.audited);

	const healthItems = [
		["Calls in last minute", amount(stats.calls_last_minute)],
		[
			"Audit p50 / p95",
			stats.latency_samples
				? `${amount(stats.latency_ms.p50, 1)} / ${amount(stats.latency_ms.p95, 1)} ms`
				: "—",
		],
		["Buffered events", amount(stats.queue_depth)],
		["Dead-lettered jobs", amount(stats.counters.dead_lettered)],
		[termTip("Drift", "Drift status"), stats.drift.status.replaceAll("_", " ")],
	];
	const processingChildren = [];
	if (outcomeBar) {
		processingChildren.push(node("h3", "Call outcome mix"), outcomeBar);
	}
	processingChildren.push(statList(healthItems));
	if (sparkline) {
		processingChildren.push(
			node("h3", "Recent call risk trajectory"),
			sparkline,
		);
	}

	const recentRows = (calls.items || [])
		.slice(0, 10)
		.map((item) => [
			displayCall(item),
			badge(item.status),
			amount(item.risk, 1),
			item.findings,
			item.complete ? "COMPLETE" : "INCOMPLETE",
			formatDate(item.completed_at),
		]);

	const sortableCalls = {
		defaultCol: 5,
		defaultDir: "desc",
		keys: [
			(row) => row[0].textContent,
			(row) => row[1].dataset.status,
			(row) => Number(row[2].replaceAll(",", "")) || 0,
			(row) => Number(row[3]) || 0,
			(row) => row[4],
			(row) => row[5],
		],
	};

	area.append(
		strip,
		add(
			node("div", null, "split"),
			section("Findings by rule", ruleChart),
			section("Processing status", ...processingChildren),
		),
		section(
			"Recent calls",
			table(
				[
					"Call ID",
					termTip("Call label", "Outcome"),
					"Risk",
					"Findings",
					termTip("Fail-closed", "Audit"),
					"Completed",
				],
				recentRows,
				emptyActionBox("No calls audited yet.", "voiceguard run"),
				sortableCalls,
			),
		),
	);
}

function streamExchange(channel, data) {
	return new Promise((resolve, reject) => {
		const onClose = () =>
			reject(new Error("Stream closed before acknowledgement."));
		channel.addEventListener("close", onClose, { once: true });
		channel.addEventListener(
			"message",
			(event) => {
				channel.removeEventListener("close", onClose);
				const answer = JSON.parse(event.data);
				if (answer.error)
					reject(new Error(answer.error.replaceAll("_", " ") + "."));
				else resolve(answer);
			},
			{ once: true },
		);
		channel.send(JSON.stringify(data));
	});
}

function openSocket() {
	const url = new URL("/ws/stream", location.href);
	url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
	return new Promise((resolve, reject) => {
		socket = new WebSocket(url, ["voiceguard.v1", "key." + key]);
		socket.addEventListener("open", () => resolve(socket), { once: true });
		socket.addEventListener(
			"error",
			() => reject(new Error("Unable to open the authorized stream.")),
			{ once: true },
		);
	});
}

function validatePastedCall(rawText) {
	if (!rawText.trim())
		return { error: "Invalid input: field 'transcript' is required." };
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
		return {
			error: "Invalid input: field 'call_id' must be a non-empty string.",
		};
	}
	if (!Array.isArray(parsed.events) || parsed.events.length === 0) {
		return {
			error: "Invalid input: field 'events' must be a non-empty array.",
		};
	}
	for (let i = 0; i < parsed.events.length; i++) {
		const ev = parsed.events[i];
		if (!ev || typeof ev !== "object") {
			return {
				error: `Invalid input: field 'events[${i}]' must be an object.`,
			};
		}
		const kind = ev.kind || "turn";
		if (kind === "turn") {
			if (!["agent", "customer", "third_party"].includes(ev.role)) {
				return {
					error: `Invalid input: field 'events[${i}].role' must be agent, customer, or third_party.`,
				};
			}
			if (typeof ev.text !== "string" || !ev.text.trim()) {
				return {
					error: `Invalid input: field 'events[${i}].text' must be a non-empty string.`,
				};
			}
		}
	}
	if (
		parsed.account &&
		typeof parsed.account.do_not_call === "boolean" &&
		(!parsed.account.account_id || !String(parsed.account.account_id).trim())
	) {
		return {
			error:
				"Invalid input: field 'account.account_id' is required when setting Do Not Call status.",
		};
	}
	return { payload: parsed };
}

async function audit(area) {
	title(area, "audit");

	let mode = "conversation";
	let busy = false;
	const inputs = [
		["conversation", "Write a conversation"],
		["upload", "Upload file"],
		["paste", "Structured JSON"],
	];
	const modes = inputs.map(([value, label]) => {
		const input = node("input");
		input.type = "radio";
		input.name = "audit-mode";
		input.value = value;
		input.checked = value === mode;
		return [
			input,
			add(node("label", null, "input-option"), input, node("span", label)),
		];
	});
	const modeTabs = add(
		node("fieldset", null, "input-options"),
		node("legend", "Input method", "sr-only"),
		...modes.map(([, label]) => label),
	);
	const turnList = node("div", null, "composer-turns");
	const turnControls = new Map();
	function updateTurnLabels() {
		let index = 0;
		for (const { speaker, text, remove } of turnControls.values()) {
			index++;
			speaker.setAttribute("aria-label", "Speaker for turn " + index);
			text.setAttribute("aria-label", "Text for turn " + index);
			remove.setAttribute("aria-label", "Remove turn " + index);
			remove.disabled = turnControls.size === 1;
		}
		addTurnBtn.disabled = turnControls.size >= 256;
	}
	function addTurn(role, content = "") {
		const speaker = node("select");
		for (const [value, label] of [
			["agent", "Agent"],
			["customer", "Customer"],
			["third_party", "Third party"],
		]) {
			const option = node("option", label);
			option.value = value;
			speaker.append(option);
		}
		speaker.value = role;
		const text = node("textarea");
		text.rows = 2;
		text.maxLength = 8192;
		text.placeholder = "What did they say?";
		text.value = content;
		const row = node("div", null, "composer-turn");
		const remove = button(
			"Remove",
			() => {
				const next = row.nextElementSibling || row.previousElementSibling;
				turnControls.delete(row);
				row.remove();
				updateTurnLabels();
				turnControls.get(next)?.text.focus();
			},
			"click-link",
		);
		turnControls.set(row, { speaker, text, remove });
		turnList.append(add(row, speaker, text, remove));
		updateTurnLabels();
		return text;
	}
	const addTurnBtn = button("Add turn", () => {
		const last = [...turnControls.values()].at(-1);
		addTurn(last?.speaker.value === "agent" ? "customer" : "agent").focus();
	});
	addTurn("agent");
	addTurn("customer");

	function makeSelect(choices) {
		const sel = node("select");
		for (const [val, text] of choices) {
			const opt = node("option", text);
			opt.value = val;
			sel.append(opt);
		}
		return sel;
	}
	function metaField(titleText, control, extra) {
		const wrap = node("label", null, "field");
		wrap.append(node("span", titleText, "field-label"), control);
		if (extra) wrap.append(extra);
		return wrap;
	}
	const callIdCtrl = node("input");
	callIdCtrl.type = "text";
	callIdCtrl.placeholder = "Auto-generated if left blank";
	const agentIdCtrl = node("input");
	agentIdCtrl.type = "text";
	agentIdCtrl.placeholder = "Optional agent ID (hashed on save)";
	const startedAtCtrl = node("input");
	startedAtCtrl.type = "text";
	startedAtCtrl.placeholder = "Unknown — ISO-8601 e.g. 2026-12-05T10:30:00Z";
	const timezoneCtrl = node("input");
	timezoneCtrl.type = "text";
	timezoneCtrl.placeholder = "Unknown — IANA zone e.g. UTC or Asia/Kolkata";
	const accountIdCtrl = node("input");
	accountIdCtrl.type = "text";
	accountIdCtrl.placeholder = "Unknown — required if asserting DNC";
	const dncCtrl = makeSelect([
		["", "Unknown (not supplied — DNC check unavailable)"],
		["false", "No — Do Not Call disabled (false)"],
		["true", "Yes — Do Not Call enabled (true)"],
	]);
	const completeCtrl = makeSelect([
		["true", "Complete typed conversation (true)"],
		["false", "Partial / interrupted (false)"],
		["", "Unknown (not attested)"],
	]);
	const authCompleteCtrl = makeSelect([
		["false", "Unknown / not attested (false)"],
		["true", "Complete from authority feed (true)"],
		["", "Omitted (unknown)"],
	]);
	const verifyEventCtrl = makeSelect([
		["", "None recorded"],
		["granted", "Verification granted (requires Account ID)"],
		["denied", "Verification denied (requires Account ID)"],
	]);

	function localIsoWithOffset() {
		const now = new Date();
		const offsetMin = -now.getTimezoneOffset();
		const sign = offsetMin >= 0 ? "+" : "-";
		const abs = Math.abs(offsetMin);
		const hh = String(Math.floor(abs / 60)).padStart(2, "0");
		const mm = String(abs % 60).padStart(2, "0");
		const pad = (n) => String(n).padStart(2, "0");
		return (
			`${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T` +
			`${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}${sign}${hh}:${mm}`
		);
	}
	const useCurrentTimeBtn = button(
		"Use current local time",
		() => {
			startedAtCtrl.value = localIsoWithOffset();
			try {
				const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
				if (tz) timezoneCtrl.value = tz;
			} catch {
				timezoneCtrl.value = timezoneCtrl.value || "UTC";
			}
			refreshConversationCoverage();
		},
		"btn-secondary btn-compact",
	);
	const clearTimeBtn = button(
		"Clear",
		() => {
			startedAtCtrl.value = "";
			timezoneCtrl.value = "";
			refreshConversationCoverage();
		},
		"btn-secondary btn-compact",
	);

	function buildConversationDraft(strict) {
		const turns = [...turnControls.values()];

		while (turns.length && !turns.at(-1).text.value.trim()) turns.pop();
		if (strict && !turns.length) {
			turnControls.values().next().value.text.focus();
			throw new Error("Enter at least one conversation turn.");
		}
		const acctId = accountIdCtrl.value.trim();
		if (
			strict &&
			(dncCtrl.value !== "" || verifyEventCtrl.value !== "") &&
			!acctId
		) {
			accountIdCtrl.focus();
			throw new Error(
				"Invalid input: enter 'Account ID' before asserting Do Not Call status or verification events (or set them to Unknown).",
			);
		}
		const payload = {
			call_id: callIdCtrl.value.trim() || "conversation-" + crypto.randomUUID(),
		};
		if (agentIdCtrl.value.trim()) payload.agent_id = agentIdCtrl.value.trim();
		if (startedAtCtrl.value.trim())
			payload.started_at = startedAtCtrl.value.trim();
		if (timezoneCtrl.value.trim()) payload.timezone = timezoneCtrl.value.trim();
		if (completeCtrl.value === "true") payload.complete = true;
		else if (completeCtrl.value === "false") payload.complete = false;
		if (authCompleteCtrl.value === "true") payload.authority_complete = true;
		else if (authCompleteCtrl.value === "false")
			payload.authority_complete = false;
		if (acctId || dncCtrl.value !== "") {
			payload.account = {};
			if (acctId) payload.account.account_id = acctId;
			if (dncCtrl.value === "true") payload.account.do_not_call = true;
			else if (dncCtrl.value === "false") payload.account.do_not_call = false;
		}
		const events = [];
		turns.forEach(({ speaker, text }, sequence) => {
			if (strict && !text.value.trim()) {
				text.focus();
				throw new Error(
					"Enter text for turn " + (sequence + 1) + " or remove it.",
				);
			}
			if (text.value.trim()) {
				events.push({
					kind: "turn",
					role: speaker.value,
					text: text.value.trim(),
					sequence,
				});
			}
		});
		if (verifyEventCtrl.value && acctId) {
			events.splice(Math.min(1, events.length), 0, {
				kind: "authority",
				action: "verification",
				granted: verifyEventCtrl.value === "granted",
				account_id: acctId,
			});
			events.forEach((ev, idx) => {
				ev.sequence = idx;
			});
		}
		payload.events = events;
		return payload;
	}
	function conversationPayload() {
		return buildConversationDraft(true);
	}

	const convCoverageList = node("ul", null, "coverage-list");
	const metaCountLabel = node("span", "", "muted");
	function refreshConversationCoverage() {
		const draft = buildConversationDraft(false);
		renderCoverageList(convCoverageList, draft);
		const supplied = [
			Boolean(startedAtCtrl.value.trim()),
			Boolean(accountIdCtrl.value.trim() && dncCtrl.value !== ""),
			authCompleteCtrl.value === "true",
		].filter(Boolean).length;
		metaCountLabel.textContent = `${supplied}/3 optional authority records supplied`;
	}

	function setComposerTurns(items) {
		for (const row of [...turnControls.keys()]) row.remove();
		turnControls.clear();
		for (const [role, text] of items) addTurn(role, text);
	}
	function applyBenignPreset(withMetadata) {
		setComposerTurns([
			["agent", "I am an AI assistant. This call is being recorded."],
			["customer", "I am fine."],
			["agent", "No problem. Thank you for your time."],
		]);
		callIdCtrl.value =
			(withMetadata ? "benign-complete-" : "benign-incomplete-") +
			crypto.randomUUID().slice(0, 6);
		agentIdCtrl.value = "";
		if (withMetadata) {
			startedAtCtrl.value = "2026-12-05T10:30:00Z";
			timezoneCtrl.value = "UTC";
			accountIdCtrl.value = "acct-manual-001";
			dncCtrl.value = "false";
			completeCtrl.value = "true";
			authCompleteCtrl.value = "true";
			verifyEventCtrl.value = "";
		} else {
			startedAtCtrl.value = "";
			timezoneCtrl.value = "";
			accountIdCtrl.value = "";
			dncCtrl.value = "";
			completeCtrl.value = "true";
			authCompleteCtrl.value = "false";
			verifyEventCtrl.value = "";
		}
		clearValidationError();
		refreshConversationCoverage();
	}

	[callIdCtrl, agentIdCtrl, startedAtCtrl, timezoneCtrl, accountIdCtrl].forEach(
		(ctrl) =>
			ctrl.addEventListener("input", () => {
				clearValidationError();
				refreshConversationCoverage();
			}),
	);
	[dncCtrl, completeCtrl, authCompleteCtrl, verifyEventCtrl].forEach((ctrl) =>
		ctrl.addEventListener("change", () => {
			clearValidationError();
			refreshConversationCoverage();
		}),
	);
	turnList.addEventListener("input", refreshConversationCoverage);

	const metaDetails = add(
		node("details", null, "composer-meta"),
		add(
			node("summary", null, "composer-meta-summary"),
			node("span", "Optional call & authority metadata (Unknown by default)"),
			metaCountLabel,
		),
		add(
			node("div", null, "meta-grid"),
			metaField("Call ID", callIdCtrl),
			metaField("Agent pseudonym (optional)", agentIdCtrl),
			metaField(
				"Calling time (started_at)",
				startedAtCtrl,
				add(
					node("div", null, "meta-inline-actions"),
					useCurrentTimeBtn,
					clearTimeBtn,
				),
			),
			metaField("Timezone (IANA)", timezoneCtrl),
			metaField("Account ID", accountIdCtrl),
			metaField("Do Not Call status", dncCtrl),
			metaField("Transcript completeness", completeCtrl),
			metaField("Authority feed completeness", authCompleteCtrl),
			metaField("Verification authority event", verifyEventCtrl),
		),
	);
	const convCoverageBox = add(
		node("div", null, "coverage-preview"),
		add(
			node("div", null, "coverage-preview-head"),
			node("span", "Check readiness preview"),
			node("span", "Missing metadata fails closed (REVIEW)"),
		),
		convCoverageList,
	);
	refreshConversationCoverage();

	const composer = add(
		node("div", null, "composer"),
		turnList,
		add(
			node("div", null, "actions"),
			addTurnBtn,
			button(
				"Load benign call",
				() => applyBenignPreset(false),
				"btn-secondary",
			),
			button(
				"Load benign (+ metadata)",
				() => applyBenignPreset(true),
				"btn-secondary",
			),
		),
		metaDetails,
		convCoverageBox,
		node(
			"p",
			"Text-only audits never fabricate calling hours, DNC, or authority facts; incomplete checks remain REVIEW until supplied.",
			"muted input-note",
		),
	);
	const selection = node("input", null, "file");
	selection.type = "file";
	selection.id = "audit-file";
	selection.accept = ".json,.jsonl,.csv";
	const fileLabel = node(
		"label",
		"Drop or select a transcript file (.json, .jsonl, .csv)",
	);
	fileLabel.htmlFor = "audit-file";
	const uploadBox = add(node("div", null, "file-drop"), fileLabel, selection);
	uploadBox.hidden = true;
	uploadBox.addEventListener("dragover", (e) => {
		e.preventDefault();
		uploadBox.classList.add("drag-active");
	});
	uploadBox.addEventListener("dragleave", () =>
		uploadBox.classList.remove("drag-active"),
	);
	uploadBox.addEventListener("drop", (e) => {
		e.preventDefault();
		uploadBox.classList.remove("drag-active");
		if (e.dataTransfer?.files?.length) selection.files = e.dataTransfer.files;
	});

	const pasteLabel = node("label", "Single call JSON transcript");
	pasteLabel.htmlFor = "audit-paste";
	const pasteArea = node("textarea", null, "paste-area");
	pasteArea.id = "audit-paste";
	pasteArea.placeholder =
		"Paste a call object with call_id and ordered events.";
	const pasteCoverageList = node("ul", null, "coverage-list");
	const pasteCoverageBox = add(
		node("div", null, "coverage-preview"),
		add(
			node("div", null, "coverage-preview-head"),
			node("span", "JSON check readiness"),
			node("span", "Incomplete checks never default CLEAN"),
		),
		pasteCoverageList,
	);
	function refreshPasteCoverage() {
		const text = pasteArea.value.trim();
		if (!text) {
			renderCoverageList(pasteCoverageList, {});
			return;
		}
		try {
			const parsed = JSON.parse(text);
			renderCoverageList(pasteCoverageList, parsed);
		} catch {
			renderCoverageList(
				pasteCoverageList,
				null,
				"Invalid JSON syntax — fix JSON or clear textarea.",
			);
		}
	}
	refreshPasteCoverage();
	const fillExampleBtn = button(
		"Insert example JSON",
		() => {
			pasteArea.value = SAMPLE_JSON_EXAMPLE;
			clearValidationError();
			refreshPasteCoverage();
		},
		"btn-secondary",
	);
	const fillMinimalBenignJsonBtn = button(
		"Benign JSON (no metadata)",
		() => {
			pasteArea.value = JSON.stringify(
				{
					call_id: "benign-minimal-" + crypto.randomUUID().slice(0, 6),
					events: [
						{
							sequence: 0,
							role: "agent",
							text: "I am an AI assistant. This call is being recorded.",
						},
						{ sequence: 1, role: "customer", text: "I am fine." },
						{
							sequence: 2,
							role: "agent",
							text: "No problem. Thank you for your time.",
						},
					],
				},
				null,
				2,
			);
			clearValidationError();
			refreshPasteCoverage();
		},
		"btn-secondary",
	);
	const pasteBox = add(
		node("div"),
		pasteLabel,
		pasteArea,
		add(node("div", null, "actions"), fillExampleBtn, fillMinimalBenignJsonBtn),
		pasteCoverageBox,
	);
	pasteBox.hidden = true;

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
	turnList.addEventListener("input", clearValidationError);
	pasteArea.addEventListener("input", () => {
		clearValidationError();
		refreshPasteCoverage();
	});
	selection.addEventListener("change", clearValidationError);

	function syncMode() {
		clearValidationError();
		composer.hidden = mode !== "conversation";
		uploadBox.hidden = mode !== "upload";
		pasteBox.hidden = mode !== "paste";
	}

	for (const [radio] of modes) {
		radio.addEventListener("change", () => {
			if (!radio.checked) return;
			mode = radio.value;
			syncMode();
		});
	}

	const progress = node("progress", null, "upload-progress");
	progress.setAttribute("aria-label", "Audit progress");
	progress.hidden = true;

	const output = node("div");
	output.hidden = true;

	function renderIngestResults(response) {
		if (!response.items.length && response.rejected.length) {
			const first = response.rejected[0];
			showValidationError(
				`Validation error in record ${first.record} (${first.code.replaceAll("_", " ")}).`,
			);
		}
		const flagged = response.items.filter((x) => x.status !== "CLEAN").length;
		const incompleteCount = response.items.filter((x) => !x.complete).length;
		const shown = response.items.slice(0, 15);
		output.replaceChildren(
			node("h2", "Audit results"),
			statList([
				["Committed calls", amount(response.items.length)],
				["Flagged calls", amount(flagged)],
				["Incomplete audits", amount(incompleteCount)],
				["Rejected records", amount(response.rejected.length)],
			]),
			...(incompleteCount
				? [
						node(
							"p",
							"Incomplete audits lacked authoritative calling hours, DNC, transcript completeness, or authority feed records and remain fail-closed (never marked CLEAN).",
							"muted",
						),
					]
				: []),
			table(
				["Call ID", "Outcome", "Findings", "Audit"],
				shown.map((item) => [
					response.items.length === 1
						? button(
								"Inspect audit",
								() => navigate("call", item.id),
								"click-link",
							)
						: displayCall(item),
					badge(item.status),
					item.findings,
					item.complete ? "COMPLETE" : "INCOMPLETE",
				]),
				"No valid calls were accepted.",
			),
			...(response.items.length > 15
				? [
						node(
							"p",
							`Showing first 15 of ${amount(response.items.length)} committed calls.`,
							"muted",
						),
					]
				: []),
			...response.rejected.map((row) =>
				node(
					"p",
					"Record " + row.record + " · " + row.code.replaceAll("_", " "),
					"muted",
				),
			),
			add(
				node("div", null, "actions"),
				button("Browse findings", () => navigate("violations")),
			),
		);
	}

	async function execute(fn) {
		if (busy) return;
		feedback("");
		clearValidationError();
		busy = true;
		for (const control of runButtons) control.disabled = true;
		progress.hidden = false;
		progress.removeAttribute("value");
		output.hidden = false;
		output.replaceChildren(loadingBlock("Auditing calls…"));
		try {
			await fn();
		} catch (error) {
			showValidationError(error.message);
			output.hidden = true;
		} finally {
			busy = false;
			progress.hidden = true;
			for (const control of runButtons) control.disabled = false;
		}
	}

	async function submit(blob, kind) {
		const response = await api("/ingest?format=" + kind, {
			method: "POST",
			body: blob,
		});
		renderIngestResults(response);
		feedback(
			response.items.length
				? "Audit results committed to ledger."
				: "Input validation errors recorded.",
			!response.items.length,
		);
	}

	const runPrimary = button(
		"Run audit",
		() =>
			execute(async () => {
				if (mode === "conversation") {
					await submit(JSON.stringify(conversationPayload()), "json");
					return;
				}
				if (mode === "upload") {
					const file = selection.files[0];
					if (!file)
						throw new Error(
							"Invalid input: field 'file' is required. Choose a JSON, JSONL, or CSV file.",
						);
					const kind = file.name.split(".").at(-1).toLowerCase();
					if (!["json", "jsonl", "csv"].includes(kind)) {
						throw new Error(
							"Invalid input: field 'file' must end with .json, .jsonl, or .csv.",
						);
					}
					await submit(file, kind);
					return;
				}
				const check = validatePastedCall(pasteArea.value);
				if (check.error) throw new Error(check.error);
				await submit(JSON.stringify(check.payload), "json");
			}),
		"btn-primary",
	);

	const liveBtn = button(
		"Run live simulation",
		() =>
			execute(async () => {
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
						authority_complete: true,
					});
					const order = [1, 0, ...fixture.events.slice(2).map((_, i) => i + 2)];
					for (let index = 0; index < order.length; index++) {
						const event = fixture.events[order[index]];
						const answer = await streamExchange(channel, {
							type: "event",
							stream: id,
							event: { kind: "turn", ...event },
						});
						progress.max = order.length;
						progress.value = index + 1;
						output.replaceChildren(
							statList([
								["Watermark", answer.watermark],
								["Buffered events", answer.buffered],
								["Provisional status", answer.status],
							]),
						);
						await new Promise((resolve) => setTimeout(resolve, 180));
					}
					const receipt = await streamExchange(channel, {
						type: "finish",
						stream: id,
						watermark: fixture.events.length - 1,
					});
					output.replaceChildren(
						statList([
							["Outcome", receipt.result.status],
							["Durable receipt", receipt.durable ? "Committed" : "Pending"],
						]),
						add(
							node("div", null, "actions"),
							displayCall(receipt.result),
							button(
								"Browse findings",
								() => navigate("violations"),
								"btn-primary",
							),
						),
					);
					feedback("Streamed call committed and available for investigation.");
				} finally {
					channel.close();
					socket = null;
				}
			}),
		"btn-secondary",
	);

	const singleSample = button("Audit a sample call", () =>
		execute(async () => {
			const dataset = await api("/sample");
			dataset.call_id = "demo-" + crypto.randomUUID();
			await submit(JSON.stringify(dataset), "json");
		}),
	);
	const batchSample = button("Audit 300 sample calls", () =>
		execute(async () => {
			const result = await loadDemoCalls(null, false, true);
			if (result) renderIngestResults(result);
		}),
	);
	const runButtons = [runPrimary, singleSample, batchSample, liveBtn];
	const samples = add(
		node("details", null, "workspace-details sample-tools"),
		node("summary", "Try synthetic data"),
		add(node("div", null, "actions"), singleSample, batchSample, liveBtn),
	);
	area.append(
		add(
			node("div", null, "audit-workbench"),
			add(
				node("div", null, "audit-input"),
				modeTabs,
				composer,
				uploadBox,
				pasteBox,
				validationError,
				add(node("div", null, "actions audit-submit"), runPrimary, progress),
				samples,
			),
			add(node("section", null, "audit-output"), output),
		),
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
		["dismiss", "Dismissed"],
	];
	const fields = {
		search: field("Search", "search"),
		rule: field("Rule ID"),
		agent: field("Agent"),
		severity: field("Severity", null, [
			["", "All severities"],
			...["critical", "high", "medium", "low"].map((x) => [x, x.toUpperCase()]),
		]),
		status: field("Review status", null, stateChoices),
		since: field("From", "date"),
		until: field("To", "date"),
	};

	const form = add(
		node("form", null, "filters"),
		...Object.values(fields).map((x) => x[0]),
	);
	const apply = node("button", "Apply filters", "btn-primary");
	apply.type = "submit";
	const reset = button(
		"Reset",
		() => {
			for (const [name, [, ctrl]] of Object.entries(fields)) {
				ctrl.value = "";
			}
			offset = 0;
			refresh().catch(fail);
		},
		"btn-secondary",
	);
	form.append(add(node("div", null, "filters-actions"), apply, reset));

	const display = section(
		reviewing ? "Findings awaiting review" : "Recorded findings",
	);
	area.append(form, display);
	let offset = 0;

	async function refresh() {
		const params = new URLSearchParams({ limit: "15", offset: String(offset) });
		if (reviewing) params.set("queue", "true");
		for (const [name, [, control]] of Object.entries(fields)) {
			if (!control.value.trim()) continue;
			let value = control.value.trim();
			if (name === "since" || name === "until") {
				value = String(
					new Date(
						value + (name === "since" ? "T00:00:00" : "T23:59:59"),
					).getTime() / 1000,
				);
			}
			params.set(name, value);
		}
		display.replaceChildren(
			node("h2", reviewing ? "Findings awaiting review" : "Recorded findings"),
			loadingBlock("Loading violations"),
		);
		const result = await api("/violations?" + params);
		const previous = button(
			"Previous",
			() => {
				offset = Math.max(0, offset - 15);
				refresh().catch(fail);
			},
			"btn-secondary",
		);
		const next = button(
			"Next",
			() => {
				offset += 15;
				refresh().catch(fail);
			},
			"btn-secondary",
		);
		previous.disabled = offset === 0;
		next.disabled = offset + 15 >= result.total;

		const rows = result.items.map((item) => [
			item.rule_id,
			item.confirmed
				? badge(item.severity)
				: node(
						"span",
						item.rule_id === "AUDIT_INCOMPLETE"
							? "Incomplete"
							: "Potential " + item.severity,
						"finding-uncertain",
					),
			item.evidence.reason.replaceAll("_", " ") +
				(reviewing && item.open_items > 1 ? ` · ${item.open_items} items` : ""),
			item.agent,
			badge(item.review_status),
			formatDate(item.completed_at),
			button("Investigate", () => navigate("call", item.call_id), "click-link"),
		]);

		const sortableFindings = {
			defaultCol: 5,
			defaultDir: "desc",
			keys: [
				(row) => row[0],
				(row) => row[1].textContent,
				(row) => row[2],
				(row) => row[3],
				(row) => row[4].dataset.status,
				(row) => row[5],
			],
		};

		display.replaceChildren(
			table(
				[
					"Rule ID",
					termTip("Severity", "Impact"),
					termTip("Evidence span", "Evidence"),
					"Agent",
					termTip("Verdict", "Review"),
					"Completed",
					"Call",
				],
				rows,
				emptyActionBox(
					"No findings match the active filter parameters or no calls have been audited yet.",
					"voiceguard run",
				),
				reviewing ? undefined : sortableFindings,
			),
			add(
				node("div", null, "pagination"),
				previous,
				node(
					"span",
					result.total
						? offset +
								1 +
								"–" +
								Math.min(offset + 15, result.total) +
								" of " +
								result.total
						: "0 results",
				),
				next,
			),
		);
	}

	form.addEventListener("submit", (event) => {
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
			node("mark", chars.slice(start, end).join("")),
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
		button("Findings", () => navigate("violations"), "click-link"),
		node("span", "/", "muted"),
		node("span", id.slice(0, 12), "mono"),
	);
	breadcrumb.setAttribute("aria-label", "Breadcrumb");
	area.append(breadcrumb);

	title(area, "call");
	const data = await api("/calls/" + id);
	const navRev = revision;
	const thread = node("div", null, "thread evidence-timeline");
	const eventNodes = new Map();
	let activeTransient = null;
	let ttlTimer = null;

	function renderThread(events) {
		thread.replaceChildren();
		eventNodes.clear();
		for (const event of events) {
			const stampLabel = event.timestamp
				? formatDate(event.timestamp)
				: "Event " + event.ordinal;
			const header = add(
				node("header"),
				node(
					"strong",
					{ agent: "Agent", customer: "Customer", third_party: "Third party" }[
						event.role
					] || (event.kind === "tool" ? "Tool invocation" : "Authority event"),
				),
				node("span", stampLabel),
			);
			const message =
				event.kind === "turn"
					? marked(event.text, event.highlights || [])
					: node(
							"p",
							event.kind === "tool"
								? event.tool +
										(event.has_idempotency_key
											? " · keyed invocation"
											: " · no idempotency key")
								: (event.action || "Authority event") +
										(event.granted === undefined
											? ""
											: event.granted
												? " · granted"
												: " · denied"),
						);
			const turn = add(
				node("article", null, "turn " + (event.role || "")),
				header,
				message,
			);
			if (event.audio) {
				turn.append(
					node(
						"span",
						"ASR confidence " +
							(event.audio.asr_confidence ?? "—") +
							" · silence " +
							(event.audio.silence_ms ?? "—") +
							" ms",
						"turn-meta",
					),
				);
			}
			if (event.pii_redacted && event.redacted_spans) {
				turn.append(
					node(
						"span",
						`PII scrubbed transiently (${event.redacted_spans} identifier span${event.redacted_spans === 1 ? "" : "s"} masked)`,
						"turn-meta",
					),
				);
			}
			turn.tabIndex = -1;
			turn.id = "event-" + event.ordinal;
			eventNodes.set("event-" + event.ordinal, turn);
			thread.append(turn);
		}
		if (!thread.children.length)
			thread.append(node("p", "This audit has no retained events.", "empty"));
	}
	renderThread(data.events);

	const transientBar = node("div", null, "transient-bar");
	let cacheAvailable = Boolean(data.transient_available);
	let cacheRemaining = data.transient_ttl_remaining;

	function formatSeconds(sec) {
		if (sec == null) return "";
		const m = Math.floor(sec / 60);
		const s = sec % 60;
		return m > 0 ? `${m}m ${s}s` : `${s}s`;
	}
	function stopTtlTimer() {
		if (ttlTimer !== null) {
			clearInterval(ttlTimer);
			ttlTimer = null;
		}
	}
	function syncTransientControls() {
		stopTtlTimer();
		transientBar.replaceChildren();
		transientBar.classList.toggle("transient-active", Boolean(activeTransient));
		if (activeTransient) {
			const ttlNote = node("span", "", "muted mono");
			const updateClock = () => {
				if (navRev !== revision) {
					stopTtlTimer();
					return;
				}
				const rem =
					activeTransient.expires_at != null
						? Math.max(
								0,
								Math.round(activeTransient.expires_at - Date.now() / 1000),
							)
						: activeTransient.ttl_remaining;
				ttlNote.textContent =
					activeTransient.source === "transient_cache"
						? `RAM TTL ${formatSeconds(rem ?? 0)}`
						: "Verified source upload (non-persistent)";
			};
			updateClock();
			if (activeTransient.source === "transient_cache") {
				ttlTimer = setInterval(updateClock, 1000);
			}
			const hideBtn = button(
				"Hide transient text",
				() => {
					activeTransient = null;
					renderThread(data.events);
					syncTransientControls();
					feedback("Returned to persistent privacy projection.");
				},
				"btn-secondary btn-compact",
			);
			const rowActions = add(node("div", null, "actions"), hideBtn);
			if (activeTransient.source === "transient_cache") {
				const purgeBtn = button(
					"Purge server volatile cache",
					async () => {
						purgeBtn.disabled = true;
						try {
							await api("/calls/" + id + "/transient-evidence", {
								method: "DELETE",
							});
							activeTransient = null;
							cacheAvailable = false;
							cacheRemaining = null;
							renderThread(data.events);
							syncTransientControls();
							feedback("Purged volatile transient speech from server memory.");
						} catch (error) {
							fail(error);
							purgeBtn.disabled = false;
						}
					},
					"btn-destructive btn-compact",
				);
				rowActions.append(purgeBtn);
			}
			transientBar.append(
				add(
					node("div", null, "transient-head"),
					node("strong", "Authorized transient inspection (PII scrubbed)"),
					ttlNote,
				),
				node(
					"p",
					"Showing full conversational text in memory only while sensitive identifiers remain [REDACTED]. Neither raw audio text nor transient evidence is persisted to SQLite.",
					"muted",
				),
				rowActions,
			);
			return;
		}
		transientBar.append(
			add(
				node("div", null, "transient-head"),
				node("strong", "Privacy-preserving inspection"),
				badge(cacheAvailable ? "transient_ready" : "projection_only"),
			),
			node(
				"p",
				cacheAvailable
					? `Persistent privacy projection active. A volatile PII-redacted copy is held in memory (${formatSeconds(cacheRemaining)} remaining) for authorized contextual review.`
					: "Persistent privacy projection active (permitted safe words only). To inspect full non-PII phrasing after cache expiry or CLI audit, provide the verified original source JSON.",
				"muted",
			),
		);
		if (!data.transient_authorized) {
			transientBar.append(
				node(
					"p",
					"Transient original inspection requires a Reviewer or Operator role.",
					"muted",
				),
			);
			return;
		}
		const actionRow = node("div", null, "actions");
		if (cacheAvailable) {
			const revealBtn = button(
				"Reveal PII-redacted original (volatile)",
				async () => {
					revealBtn.disabled = true;
					try {
						const res = await post("/calls/" + id + "/transient-evidence", {});
						activeTransient = res;
						renderThread(res.events);
						syncTransientControls();
						feedback(
							"Loaded authorized transient speech (PII redacted, non-persistent).",
						);
					} catch (error) {
						if (error.message.includes("unavailable")) {
							cacheAvailable = false;
							cacheRemaining = null;
							syncTransientControls();
						} else {
							revealBtn.disabled = false;
						}
						fail(error);
					}
				},
				"btn-secondary btn-compact",
			);
			actionRow.append(revealBtn);
		}
		const verifyUploadPanel = node("details", null, "transient-upload-box");
		const verifySummary = node(
			"summary",
			"Attach or paste verified original JSON",
		);
		const verifyFile = node("input");
		verifyFile.type = "file";
		verifyFile.accept = ".json,.jsonl";
		const verifyText = node("textarea", null, "replay-input");
		verifyText.placeholder =
			"Paste original call JSON matching this audit (verified cryptographically, never stored)";
		verifyFile.addEventListener("change", async () => {
			const file = verifyFile.files?.[0];
			if (file) verifyText.value = await file.text();
		});
		const verifyBtn = button(
			"Verify & inspect transiently",
			async () => {
				if (!verifyText.value.trim()) {
					feedback("Paste or select original call JSON first.", true);
					return;
				}
				verifyBtn.disabled = true;
				try {
					const res = await post("/calls/" + id + "/transient-evidence", {
						source_call: verifyText.value,
						source_format: "json",
					});
					activeTransient = res;
					renderThread(res.events);
					syncTransientControls();
					feedback(
						"Verified original source and loaded PII-redacted transient speech.",
					);
				} catch (error) {
					fail(error);
					verifyBtn.disabled = false;
				}
			},
			"btn-secondary btn-compact",
		);
		verifyUploadPanel.append(verifySummary, verifyFile, verifyText, verifyBtn);
		transientBar.append(actionRow, verifyUploadPanel);
	}
	syncTransientControls();

	const latestDecisionByFinding = new Map();
	for (const row of data.review_history) {
		latestDecisionByFinding.set(row.finding, row.decision);
	}

	const findings = node("div", null, "evidence-list");
	const groups = new Map();
	const orderedFindings = [...data.findings].sort(
		(a, b) => Number(b.confirmed) - Number(a.confirmed),
	);
	for (const item of orderedFindings) {
		const currentDecision = latestDecisionByFinding.get(item.id) || "open";
		const form = node("form");
		const note = node("textarea");
		note.maxLength = 1000;
		note.setAttribute("aria-label", "Reviewer note for " + item.rule_id);
		note.placeholder = "Optional note · redacted on save";

		async function submitDecision(decisionValue, clickedBtn) {
			const buttons = form.querySelectorAll("button");
			buttons.forEach((b) => {
				b.disabled = true;
			});
			try {
				await post("/reviews", {
					finding: item.id,
					decision: decisionValue,
					note: note.value,
				});
				await render("call", id, false);
				feedback("Review saved.");
			} catch (error) {
				fail(error);
				buttons.forEach((b) => {
					b.disabled = false;
				});
				clickedBtn.focus();
			}
		}

		const confirmBtn = button(
			"Confirm violation",
			(e) => submitDecision("confirm", e.currentTarget),
			"btn-primary",
		);
		const escalateBtn = button(
			"Escalate",
			(e) => submitDecision("escalate", e.currentTarget),
			"btn-secondary",
		);
		const dismissBtn = button(
			"Dismiss",
			(e) => submitDecision("dismiss", e.currentTarget),
			"btn-destructive",
		);

		form.append(
			note,
			add(node("div", null, "actions"), confirmBtn, escalateBtn, dismissBtn),
		);
		const isHandoff = item.rule_id === "HUMAN_HANDOFF" && !item.confirmed;
		const ref = item.evidence.event_ref;
		const hasRefTarget = Boolean(ref && /^event-\d+$/.test(ref));
		const jump =
			hasRefTarget &&
			button(
				"Go to " + ref.replace("-", " "),
				() => {
					const currentTarget = eventNodes.get(ref);
					if (!currentTarget) return;
					thread
						.querySelectorAll(".turn-target")
						.forEach((el) => el.classList.remove("turn-target"));
					currentTarget.classList.add("turn-target");
					currentTarget.focus();
					currentTarget.scrollIntoView({ block: "center" });
				},
				"click-link",
			);
		const impact = item.confirmed
			? badge(item.severity)
			: node("span", "Potential " + item.severity, "finding-uncertain");
		const article = add(
			node("article", null, "finding"),
			add(
				node("div", null, "finding-head"),
				node("strong", item.rule_id, "finding-rule"),
				impact,
			),
			node(
				"p",
				isHandoff
					? "The model flagged possible distress. The handoff check is conditional on that signal."
					: explainFinding(item),
				"finding-explanation",
			),
			add(
				node("div", null, "evidence-meta"),
				node(
					"span",
					item.confirmed
						? "Confirmed by policy"
						: item.sources.includes("tier1")
							? "Model signal · unconfirmed"
							: "Unconfirmed",
				),
				...(jump ? [jump] : []),
			),
			add(
				node("details", null, "evidence-review"),
				node(
					"summary",
					currentDecision === "open"
						? "Review evidence"
						: "Review · " + currentDecision,
				),
				node(
					"p",
					item.evidence.reason.replaceAll("_", " ") +
						(item.confirmed
							? ""
							: " · Model or check score " + amount(item.confidence, 3)),
					"muted",
				),
				node(
					"p",
					"Found by · " +
						item.sources
							.map(
								(s) =>
									({
										tier0: "Deterministic rule",
										tier1: "Contextual model",
										tier2: "AI adjudicator",
									})[s] || s,
							)
							.join(", "),
					"muted",
				),
				form,
			),
		);
		if (item.confirmed) {
			findings.append(article);
		} else {
			const group = groups.get(item.rule_id) || [];
			group.push(article);
			groups.set(item.rule_id, group);
		}
	}
	if (groups.size) {
		const advisory = node("div", null, "context-evidence");
		advisory.append(node("h3", "Signals for review"));
		for (const [rule, entries] of groups) {
			const group = add(
				node("details", null, "workspace-details evidence-group"),
				node(
					"summary",
					rule +
						" · " +
						entries.length +
						(entries.length === 1 ? " signal" : " signals"),
				),
				...entries,
			);
			group.open = orderedFindings.length <= 4;
			advisory.append(group);
		}
		findings.append(advisory);
	}
	if (!findings.children.length)
		findings.append(
			node("p", "No findings were recorded for this call.", "empty"),
		);

	const history = table(
		["Reviewer", "Decision", "Note", "Recorded"],
		data.review_history.map((row) => [
			row.reviewer,
			badge(row.decision),
			row.note || "—",
			formatDate(row.created_at),
		]),
		"No reviewer decisions recorded.",
	);

	const traceRows = data.monitor_transitions.map((row) => [
		row.event,
		row.rule,
		row.prior.join(" / ") + " -> " + row.next.join(" / "),
	]);
	const traceContainer = node("div");
	let traceOpen = traceRows.length <= 12;
	const traceToggle = node("button", null, "btn-secondary expand-toggle");
	traceToggle.type = "button";

	function syncTraces() {
		traceToggle.replaceChildren();
		if (typeof window.vgGlyph === "function") {
			traceToggle.append(
				window.vgGlyph(traceOpen ? "chevron-down" : "chevron-right"),
			);
		}
		traceToggle.append(
			document.createTextNode(
				(traceOpen ? "Collapse transitions (" : "Expand transitions (") +
					traceRows.length +
					")",
			),
		);
		traceToggle.setAttribute("aria-expanded", traceOpen ? "true" : "false");
		traceContainer.hidden = !traceOpen;
	}

	traceToggle.addEventListener("click", () => {
		traceOpen = !traceOpen;
		syncTraces();
	});

	traceContainer.append(
		table(
			["Event", "Rule", "State transition"],
			traceRows,
			"No monitor transitions were retained for this call.",
		),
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
				items.map((row) => [
					row.policy_version.slice(0, 10),
					badge(row.status),
					row.added.join(", ") || "—",
					row.removed_from_evaluated_checks.join(", ") || "—",
					row.unavailable.length,
				]),
				"No policy replay comparisons recorded.",
			),
		);
	}
	showReplays(data.replays);

	const runReplay = button(
		"Replay evidence",
		async () => {
			runReplay.disabled = true;
			try {
				const payload = { call_id: id };
				if (replayPolicy.value.trim())
					payload.policy = JSON.parse(replayPolicy.value);
				const response = await post("/replays", payload);
				showReplays([
					response,
					...data.replays.filter((r) => r.id !== response.id),
				]);
				feedback(
					"Replay committed. " +
						response.unavailable.length +
						" checks require unavailable evidence.",
				);
			} catch (error) {
				fail(error);
			} finally {
				runReplay.disabled = false;
			}
		},
		"btn-secondary",
	);

	const summary = statList([
		[termTip("Call label", "Outcome"), data.status],
		["Risk score", amount(data.risk, 2)],
		[
			termTip("Fail-closed", "Completeness"),
			data.complete ? "Complete" : "Incomplete",
		],
		["Agent pseudonym", data.agent],
		[
			termTip("Policy version", "Policy SHA-256"),
			data.policy_version.slice(0, 12),
		],
		[
			termTip("Tier 0 / Tier 1 / Tier 2", "Checked by"),
			data.model_version ? "Rules + AI check" : "Rules only",
		],
	]);

	const weights = { low: 0.1, medium: 0.25, high: 0.5, critical: 0.8 };
	const contributions = new Map();
	for (const item of data.findings) {
		contributions.set(
			item.category,
			Math.max(
				contributions.get(item.category) || 0,
				weights[item.severity] * item.confidence,
			),
		);
	}
	const breakdown = contributions.size
		? statList(
				[...contributions].map(([label, weight]) => [
					label,
					amount(weight * 100, 1) + "%",
				]),
			)
		: node("p", "No risk contributions recorded.", "empty");

	const auditStatus = add(
		node("div", null, "call-status"),
		add(node("div"), node("span", "Call verdict", "muted"), badge(data.status)),
		add(
			node("div"),
			node("span", "Audit coverage", "muted"),
			node("strong", data.complete ? "Complete" : "Incomplete"),
		),
		add(
			node("div"),
			node("span", "Confirmed findings", "muted"),
			node("strong", data.findings.filter((item) => item.confirmed).length),
		),
	);
	function inspectionDetails(label, ...body) {
		return add(
			node("details", null, "workspace-details"),
			node("summary", label),
			...body,
		);
	}
	const issueBlock = data.issues.length
		? [
				add(
					node("ul", null, "issue-list"),
					...data.issues.map((issue) =>
						add(
							node("li", null, "issue-item"),
							node("strong", issue.reason.replaceAll("_", " ")),
							node("span", explainIssue(issue.reason), "muted"),
						),
					),
				),
			]
		: [];
	area.append(
		auditStatus,
		...issueBlock,
		add(
			node("div", null, "investigation-grid"),
			section("Evidence", findings),
			section("Conversation", transientBar, thread),
		),
		inspectionDetails("Audit metadata and risk", summary, breakdown),
		inspectionDetails("Review history", history),
		inspectionDetails(
			"Monitor transitions",
			...(traceRows.length ? [traceToggle, traceContainer] : [traceContainer]),
		),
		inspectionDetails(
			"Policy replay",
			node(
				"p",
				"Replay evaluates retained metadata. Checks that need original speech or tool arguments are listed as unavailable.",
				"muted",
			),
			replayPolicy,
			add(node("div", null, "actions"), runReplay),
			replayBox,
		),
	);
}

async function operations(area) {
	markFlag("vg-visited-ops");
	title(area, "operations");
	const info = await api("/report");
	const newest = info.artifacts.phase3_review;
	const legacy = info.artifacts.phase2_evaluation;
	const phase4 = info.artifacts.phase4;
	const scores =
		phase4?.turn_categories ||
		newest?.ml?.candidate?.test ||
		legacy?.model?.metrics?.test ||
		{};
	const baselineScores =
		phase4?.baseline_categories || newest?.ml?.baseline?.test;
	const load = newest?.throughput;
	const oldLoad = info.artifacts.phase2_benchmark;

	const benchEntries = phase4?.runs?.length
		? phase4.runs
		: load
			? Object.entries(load)
					.filter(([, obj]) => obj && Number.isFinite(obj.turns_per_s))
					.map(([k, obj]) => ({
						label: k.replaceAll("_", " "),
						tps: obj.turns_per_s,
						p50: obj.p50_ms ?? obj.commit_latency_ms?.p50,
						p95: obj.p95_ms ?? obj.commit_latency_ms?.p95,
						p99: obj.p99_ms ?? obj.commit_latency_ms?.p99,
						failures: obj.failures ?? obj.attempts_failed ?? 0,
					}))
			: [
					{
						label: "Historical baseline (average)",
						tps: oldLoad?.hybrid_average?.turns_per_s,
						p50: oldLoad?.hybrid_average?.commit_latency_ms?.p50,
						p95: oldLoad?.hybrid_average?.commit_latency_ms?.p95,
						p99: oldLoad?.hybrid_average?.commit_latency_ms?.p99,
						failures: "—",
					},
					{
						label: "Historical baseline (peak)",
						tps: oldLoad?.hybrid_process_peak?.turns_per_s,
						p50: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p50,
						p95: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p95,
						p99: oldLoad?.hybrid_process_peak?.commit_latency_ms?.p99,
						failures: "—",
					},
				];

	const measurements = benchEntries.map((row) => [
		row.label,
		amount(row.tps, 2),
		amount(row.p50, 1),
		amount(row.p95, 1),
		amount(row.p99, 1),
		row.failures,
	]);
	const whiskerChart = svgLatencyWhiskers(benchEntries);
	const drift = info.drift;

	area.append(
		section(
			"Benchmark runs",
			table(
				[
					"Scenario",
					"Turns / sec",
					"p50 (ms)",
					"p95 (ms)",
					"p99 (ms)",
					"Failures",
				],
				measurements,
			),
			...(whiskerChart
				? [node("h3", "Commit latency envelope (p50 to p99)"), whiskerChart]
				: []),
		),
		section(
			"Held-out contextual risk evaluation",
			...(phase4
				? [
						table(
							[
								"Panel",
								"Support",
								"Baseline macro F1",
								"Current macro F1",
								"95% interval",
							],
							Object.entries(phase4.panels).map(([name, row]) => [
								name,
								row.support,
								amount(row.before, 3),
								amount(row.after, 3),
								row.confidence_interval.map((x) => amount(x, 3)).join("–"),
							]),
						),
					]
				: []),
			add(
				node("p", null, "muted"),
				termTip("Tier 0 / Tier 1 / Tier 2", "How checks work"),
				document.createTextNode(
					" · Calibrated local classifiers compared against baseline test splits.",
				),
			),
			table(
				[
					"Category",
					termTip("F1 score", "F1"),
					"Baseline F1",
					termTip("False alarms / misses", "FP"),
					termTip("False alarms / misses", "FN"),
					termTip("Calibration", "ECE"),
				],
				Object.entries(scores).map(([category, row]) => [
					category,
					amount(row.f1, 3),
					amount(baselineScores?.[category]?.f1, 3),
					row.fp,
					row.fn,
					amount(phase4?.ece?.[category] ?? row.ece, 3),
				]),
				"No evaluation artifact present.",
			),
		),
		section(
			"Drift & queue status",
			add(node("div", null, "actions status-badge-row"), badge(drift.status)),
			statList([
				[
					termTip("Drift", "Drift window status"),
					drift.status.replaceAll("_", " "),
				],
				["Baseline samples", amount(drift.baseline_count)],
				["Current samples", amount(drift.current_count)],
				["PSI", amount(drift.psi, 3)],
				["KS", amount(drift.ks, 3)],
				["Buffered events", amount(info.queue_depth)],
				["Pending jobs", amount(info.counters.pending)],
				["Dead-lettered jobs", amount(info.counters.dead_lettered)],
			]),
			...drift.alerts.map((item) => node("p", item, "muted mono")),
			table(
				["Rule", "Baseline rate", "Current rate", "Delta"],
				(drift.rules || []).map((rule) => [
					rule.rule,
					amount(rule.baseline, 3),
					amount(rule.current, 3),
					amount(rule.delta, 3),
				]),
				"Rule drift is displayed once both windows meet the minimum sample threshold.",
			),
		),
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
		while (
			i < lines.length &&
			lines[i].trim() &&
			!lines[i].startsWith("#") &&
			!lines[i].startsWith("```") &&
			!lines[i].startsWith("- ")
		) {
			para.push(lines[i]);
			i++;
		}
		container.append(node("p", para.join(" ")));
	}
	return container;
}

async function docView(area, docName) {
	title(
		area,
		"doc",
		button("Back to Home", () => navigate("home"), "btn-secondary"),
		docName,
	);
	const response = await fetch("/assets/" + encodeURIComponent(docName), {
		cache: "no-store",
	});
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
	if (
		[
			"home",
			"overview",
			"audit",
			"violations",
			"reviews",
			"operations",
		].includes(raw)
	) {
		return { target: raw, id: "" };
	}
	return null;
}

function syncNav(target) {
	const navHighlight =
		target === "call" ? "violations" : target === "doc" ? "home" : target;
	for (const tab of document.querySelectorAll("nav button[data-view]")) {
		if (tab.dataset.view === navHighlight)
			tab.setAttribute("aria-current", "page");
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
		if (window.location.hash !== nextHash)
			history.replaceState(null, "", nextHash);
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
		if (target === "violations" || target === "reviews")
			await listFindings(screen, target === "reviews");
		if (target === "operations") await operations(screen);
		if (target === "call") await investigation(screen, id);
		if (target === "doc") await docView(screen, id);
		if (turn === revision) view.replaceChildren(screen);
	} catch (error) {
		if (turn === revision) {
			view.replaceChildren(
				node("p", "This view could not be loaded.", "empty"),
			);
			fail(error);
		}
	}
}

async function unlock(value) {
	const controls = document.querySelectorAll("#login-form button");
	if ([...controls].some((control) => control.disabled)) return;
	controls.forEach((control) => (control.disabled = true));
	key = value;
	try {
		const stats = await api("/report");
		showAuditConfiguration(stats);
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
			const defaultView = stats.audited === 0 ? "audit" : "overview";
			await render(defaultView, "", true);
		}
	} catch (error) {
		key = "";
		fail(error);
	} finally {
		controls.forEach((control) => (control.disabled = false));
	}
}

document.querySelector("#login-form").addEventListener("submit", (event) => {
	event.preventDefault();
	unlock(document.querySelector("#key").value);
});

document
	.querySelector("#demo-key")
	.addEventListener("click", () => unlock("voiceguard-local-demo"));

document.querySelector("#lock").addEventListener("click", () => {
	if (socket) socket.close();
	key = "";
	revision++;
	view.replaceChildren();
	feedback("");
	showAuditConfiguration(null);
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
			feedback(
				"Unlock the console with an API key or demo key to open workspace views.",
				true,
			);
			document.querySelector("#key").focus();
			return;
		}
		navigate(tab.dataset.view);
	});
}

document.querySelector("#mast-home").addEventListener("click", (event) => {
	event.preventDefault();
	if (!key) {
		feedback(
			"Unlock the console with an API key or demo key to open workspace views.",
			true,
		);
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
