"use strict";

(function () {
  const STORAGE_KEY = "vg-theme";
  const VALID = new Set(["light", "dark", "system"]);
  const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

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
      const active = btn.dataset.themeChoice === pref;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function apply(pref) {
    const resolved = resolve(pref);
    const root = document.documentElement;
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
      /* storage unavailable */
    }
    apply(next);
  }

  apply(getPref());

  if (media && typeof media.addEventListener === "function") {
    media.addEventListener("change", function () {
      if (getPref() === "system") apply("system");
    });
  }

  window.addEventListener("DOMContentLoaded", function () {
    syncButtons(getPref());
  });

  window.vgTheme = {
    getPref: getPref,
    setPref: setPref,
    getResolved: function () {
      return resolve(getPref());
    }
  };
})();
