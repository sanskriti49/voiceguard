"use strict";

(function () {
	const STORAGE_KEY = "vg-theme";
	const VALID = new Set(["light", "dark", "system"]);
	const media = window.matchMedia
		? window.matchMedia("(prefers-color-scheme: dark)")
		: null;

	function getPref() {
		try {
			const saved = localStorage.getItem(STORAGE_KEY);
			return VALID.has(saved) ? saved : "system";
		} catch {
			return "system";
		}
	}

	function resolve(pref) {
		if (pref === "light" || pref === "dark") return pref;
		return media && media.matches ? "dark" : "light";
	}

	function syncButtons(pref) {
		for (const btn of document.querySelectorAll("[data-theme-choice]")) {
			btn.setAttribute(
				"aria-pressed",
				btn.dataset.themeChoice === pref ? "true" : "false",
			);
		}
	}

	/* animate=false on first paint so the page never fades in from the wrong theme */
	function apply(pref, animate) {
		const resolved = resolve(pref);
		const root = document.documentElement;
		if (animate) {
			root.classList.add("theme-switching");
			requestAnimationFrame(() =>
				requestAnimationFrame(() => root.classList.remove("theme-switching")),
			);
		}
		root.dataset.theme = resolved;
		root.dataset.themePref = pref;
		const meta = document.querySelector('meta[name="color-scheme"]');
		if (meta) meta.setAttribute("content", resolved);
		syncButtons(pref);
		return resolved;
	}

	function setPref(pref) {
		const next = VALID.has(pref) ? pref : "system";
		try {
			localStorage.setItem(STORAGE_KEY, next);
		} catch {
			/* storage unavailable: the choice still applies for this page view */
		}
		apply(next, true);
	}

	apply(getPref(), false);

	if (media && typeof media.addEventListener === "function") {
		media.addEventListener("change", function () {
			if (getPref() === "system") apply("system", true);
		});
	}

	/* Keep other open tabs in step when the theme is changed in one of them */
	window.addEventListener("storage", function (event) {
		if (event.key === STORAGE_KEY) apply(getPref(), true);
	});

	window.addEventListener("DOMContentLoaded", function () {
		syncButtons(getPref());
	});

	window.vgTheme = {
		getPref: getPref,
		setPref: setPref,
		getResolved: function () {
			return resolve(getPref());
		},
	};
})();
