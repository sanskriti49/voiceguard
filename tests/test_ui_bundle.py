import re
from pathlib import Path

from fastapi.testclient import TestClient

from voiceguard.config import Principal, ServiceConfig
from voiceguard.service import create_app

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "src" / "voiceguard" / "web"
UI_FONTS_DIR = ROOT / "ui" / "static" / "fonts"

BANNED_LITERALS = (
    "lucide",
    "feather",
    "fontawesome",
    "border-radius: 9999px",
    "9999px",
    "linear-gradient",
    "backdrop-filter",
    "@keyframes pulse",
    "http://",
    "https://",
    "#0f5257",
    "#4fb3ae",
)


def _ui_text_assets() -> list[Path]:
    return sorted(
        path
        for path in WEB_DIR.rglob("*")
        if path.is_file() and path.suffix in {".html", ".css", ".js", ".svg"}
    )


def _lum(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255.0 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(c1: str, c2: str) -> float:
    hi, lo = sorted((_lum(c1), _lum(c2)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _parse_tokens() -> tuple[dict[str, str], dict[str, str]]:
    text = (WEB_DIR / "tokens.css").read_text(encoding="utf-8")
    light_block, dark_block = text.split(':root[data-theme="dark"]', maxsplit=1)
    pair_re = re.compile(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;")
    return dict(pair_re.findall(light_block)), dict(pair_re.findall(dark_block))


def test_ui_bundle_contains_no_banned_patterns_or_external_urls():
    assets = _ui_text_assets()
    assert assets, "Expected UI assets under src/voiceguard/web"
    for path in assets:
        content = path.read_text(encoding="utf-8")
        lowered = content.lower()
        for token in BANNED_LITERALS:
            assert token not in lowered, f"Banned token {token!r} found in {path.name}"
        assert not re.search(r"border-radius\s*:\s*50%", lowered), (
            f"Banned 50% border-radius found in {path.name}"
        )
        if path.name != "tokens.css":
            hexes = re.findall(r"#[0-9a-fA-F]{3,8}\b", content)
            assert not hexes, (
                f"Hardcoded hex colour {hexes} found outside tokens.css in {path.name}"
            )


def test_ui_glossary_and_no_cli_only_empty_states():
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    required_terms = (
        "Verdict",
        "Severity",
        "Call label",
        "Tier 0 / Tier 1 / Tier 2",
        "Fail-closed",
        "Policy version",
        "Drift",
        "Evidence span",
    )
    glossary_block = app_js.split("const GLOSSARY = {", 1)[1].split("};", 1)[0]
    for term in required_terms:
        assert f'"{term}"' in glossary_block or re.search(
            rf"\b{re.escape(term)}\s*:", glossary_block
        ), f"Missing glossary definition for {term}"

    used_tips = set(re.findall(r'termTip\(\s*"([^"]+)"', app_js))
    assert used_tips, "Expected jargon tooltips in app.js"
    for tip_term in used_tips:
        assert f'"{tip_term}"' in glossary_block or re.search(
            rf"\b{re.escape(tip_term)}\s*:", glossary_block
        ), f"Tooltip term {tip_term!r} missing from GLOSSARY"

    assert "run voiceguard" not in app_js.lower()


def test_theme_tokens_meet_wcag_aa_contrast():
    light, dark = _parse_tokens()
    for name, tokens in (("light", light), ("dark", dark)):
        paper = tokens["--paper"]
        surface = tokens["--surface"]
        accent = tokens["--accent"]
        accent_ink = tokens["--accent-ink"]
        muted = tokens["--muted"]
        focus_ring = tokens["--focus-ring"]

        assert _contrast(accent, paper) >= 4.5, f"{name} accent-on-paper below 4.5"
        assert _contrast(accent_ink, accent) >= 4.5, f"{name} accent-ink-on-accent below 4.5"
        assert _contrast(muted, paper) >= 4.5, f"{name} muted-on-paper below 4.5"
        assert _contrast(focus_ring, paper) >= 3.0, f"{name} focus-ring-on-paper below 3.0"

        for sev in ("info", "low", "medium", "high", "critical"):
            graphic = tokens[f"--sev-{sev}"]
            text = tokens[f"--sev-{sev}-text"]
            assert _contrast(graphic, paper) >= 3.0, f"{name} {sev} graphic on paper below 3.0"
            assert _contrast(graphic, surface) >= 3.0, f"{name} {sev} graphic on surface below 3.0"
            assert _contrast(text, paper) >= 4.5, f"{name} {sev} text on paper below 4.5"
            assert _contrast(text, surface) >= 4.5, f"{name} {sev} text on surface below 4.5"


def test_ui_fonts_and_preloads_are_self_hosted_and_constrained():
    woff2_files = list(UI_FONTS_DIR.glob("*.woff2"))
    license_files = list(UI_FONTS_DIR.glob("OFL*.txt"))
    assert len(woff2_files) >= 5
    assert len(license_files) >= 3

    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    preloads = re.findall(r'<link[^>]+rel=["\']preload["\'][^>]*>', html)
    assert len(preloads) == 2

    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    assert "font-display: swap" in css
    assert "lining-nums tabular-nums" in css


def test_ui_static_assets_policy_summary_and_docs_served(default_policy, tmp_path):
    key = "test-only-secret-123"
    cfg = ServiceConfig.model_validate(
        {
            "database": str(tmp_path / "ui.db"),
            "principals": [Principal.model_validate({"name": "operator", "key": key})],
        }
    )
    with TestClient(create_app(cfg, default_policy)) as client:
        for route in (
            "/",
            "/assets/tokens.css",
            "/assets/styles.css",
            "/assets/app.js",
            "/assets/theme.js",
            "/assets/icons.js",
            "/assets/favicon.png",
            "/assets/README.md",
            "/assets/SUBMISSION.md",
            "/static/fonts/ibm-plex-sans-latin-400-normal.woff2",
            "/static/fonts/source-serif-4-latin-600-normal.woff2",
            "/static/fonts/ibm-plex-mono-latin-400-normal.woff2",
        ):
            response = client.get(route)
            assert response.status_code == 200, route

        assert client.get("/policy/summary").status_code == 401
        summary = client.get("/policy/summary", headers={"x-api-key": key})
        assert summary.status_code == 200
        body = summary.json()
        assert body["version"] == default_policy.version
        assert body["sha256"] == default_policy.sha256
        assert body["rule_count"] == len(default_policy.rules)
        assert len(body["rules"]) == len(default_policy.rules)
        first = body["rules"][0]
        assert {"id", "name", "category", "severity", "description", "enabled"} <= set(first)
