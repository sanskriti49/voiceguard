"use strict";

(function () {
	const probe = document.createElement("template");
	probe.innerHTML = "<svg></svg>";
	const NS = probe.content.firstChild.namespaceURI;

	/* 16px grid, 1.5px rounded stroke. Severity icons differ by SHAPE as well as
     colour, so they stay readable for colour-blind users:
       info = circle "i"   low = ringed dot   medium = triangle "!"
       high = diamond "!"  critical = solid diamond "!"   clean = circle check */
	const CIRCLE = "M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2z";

	const GLYPHS = {
		info: [{ d: CIRCLE }, { d: "M8 7.3V11" }, { d: "M8 5v.01" }],
		low: [
			{ d: CIRCLE },
			{ d: "M8 6.2a1.8 1.8 0 1 0 0 3.6A1.8 1.8 0 0 0 8 6.2z", fill: true },
		],
		medium: [
			{ d: "M8 2.2L14.2 13H1.8z" },
			{ d: "M8 6.6v3" },
			{ d: "M8 11.3v.01" },
		],
		high: [
			{ d: "M8 1.8L14.2 8L8 14.2L1.8 8z" },
			{ d: "M8 5.4v3.2" },
			{ d: "M8 10.8v.01" },
		],
		critical: [
			{
				d: "M8 1L15 8L8 15L1 8z M7.2 4.4h1.6v4.4H7.2z M7.2 9.9h1.6v1.7H7.2z",
				fill: true,
				evenodd: true,
			},
		],
		clean: [{ d: CIRCLE }, { d: "M5.2 8.2l2 2l3.8-4.2" }],
		"checkbox-done": [
			{
				d: "M3.5 2.5h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1z",
			},
			{ d: "M5.2 8.2l2 2l3.6-4" },
		],
		"sort-asc": [{ d: "M8 13V3M4.5 6.5L8 3l3.5 3.5" }],
		"sort-desc": [{ d: "M8 3v10M4.5 9.5L8 13l3.5-3.5" }],
		"chevron-right": [{ d: "M6 3.5L10.5 8L6 12.5" }],
		"chevron-down": [{ d: "M3.5 6L8 10.5L12.5 6" }],
		"arrow-right": [{ d: "M3 8h10M9 4l4 4l-4 4" }],
		close: [{ d: "M4 4l8 8M12 4l-8 8" }],
		search: [
			{ d: "M7 2.5a4.5 4.5 0 1 0 0 9a4.5 4.5 0 0 0 0-9z" },
			{ d: "M10.4 10.4l3.1 3.1" },
		],
	};

	function createGlyph(name, cls, size) {
		const spec = GLYPHS[name] || GLYPHS.info;
		const px = String(size || 14);
		const svg = document.createElementNS(NS, "svg");
		svg.setAttribute("viewBox", "0 0 16 16");
		svg.setAttribute("width", px);
		svg.setAttribute("height", px);
		svg.setAttribute("aria-hidden", "true");
		svg.setAttribute("focusable", "false");
		svg.setAttribute("fill", "none");
		svg.setAttribute("stroke", "currentColor");
		svg.setAttribute("stroke-width", "1.5");
		svg.setAttribute("stroke-linecap", "round");
		svg.setAttribute("stroke-linejoin", "round");
		if (cls) svg.setAttribute("class", cls);
		for (const shape of spec) {
			const path = document.createElementNS(NS, "path");
			path.setAttribute("d", shape.d);
			if (shape.fill) {
				path.setAttribute("fill", "currentColor");
				path.setAttribute("stroke", "none");
			}
			if (shape.evenodd) path.setAttribute("fill-rule", "evenodd");
			svg.appendChild(path);
		}
		return svg;
	}

	window.vgGlyph = createGlyph;
})();
