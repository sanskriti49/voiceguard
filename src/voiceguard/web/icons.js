"use strict";

(function () {
  const probe = document.createElement("template");
  probe.innerHTML = "<svg></svg>";
  const NS = probe.content.firstChild.namespaceURI;

  /* 10-glyph custom inline SVG set on 16px grid, 1.5px stroke, square caps, miter joins. */
  const GLYPHS = {
    info: [
      { tag: "rect", x: "3", y: "3", width: "10", height: "10", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    low: [
      { tag: "rect", x: "3", y: "3", width: "10", height: "10", fill: "currentColor", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    medium: [
      { tag: "polygon", points: "8,2.5 14,13 2,13", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    high: [
      { tag: "polygon", points: "8,2 14,8 8,14 2,8", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    critical: [
      { tag: "polygon", points: "8,1.75 14.25,8 8,14.25 1.75,8", fill: "none", stroke: "currentColor", "stroke-width": "2.2" },
      { tag: "polygon", points: "8,4.6 11.4,8 8,11.4 4.6,8", fill: "currentColor", stroke: "none" }
    ],
    clean: [
      { tag: "polyline", points: "3,8.5 6.5,12 13,4.5", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    "checkbox-done": [
      { tag: "rect", x: "2.5", y: "2.5", width: "11", height: "11", fill: "none", stroke: "currentColor", "stroke-width": "1.5" },
      { tag: "polyline", points: "5,8.2 7.2,10.5 11.2,5.8", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    "sort-asc": [
      { tag: "path", d: "M8 13V3M4.5 6.5L8 3L11.5 6.5", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    "sort-desc": [
      { tag: "path", d: "M8 3V13M4.5 9.5L8 13L11.5 9.5", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    "chevron-right": [
      { tag: "polyline", points: "6,3.5 10.5,8 6,12.5", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ],
    "chevron-down": [
      { tag: "polyline", points: "3.5,6 8,10.5 12.5,6", fill: "none", stroke: "currentColor", "stroke-width": "1.5" }
    ]
  };

  function createGlyph(name, cls) {
    const spec = GLYPHS[name] || GLYPHS.info;
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("stroke-linecap", "square");
    svg.setAttribute("stroke-linejoin", "miter");
    if (cls) svg.setAttribute("class", cls);
    for (const shape of spec) {
      const node = document.createElementNS(NS, shape.tag);
      for (const [attr, value] of Object.entries(shape)) {
        if (attr !== "tag") node.setAttribute(attr, value);
      }
      svg.appendChild(node);
    }
    return svg;
  }

  window.vgGlyph = createGlyph;
})();
