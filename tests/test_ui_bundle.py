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
)


def _ui_text_assets() -> list[Path]:
    return sorted(
        path
        for path in WEB_DIR.rglob("*")
        if path.is_file() and path.suffix in {".html", ".css", ".js", ".svg"}
    )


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
    assert "tabular-nums" in css


def test_ui_static_assets_and_fonts_served(default_policy, tmp_path):
    cfg = ServiceConfig.model_validate(
        {
            "database": str(tmp_path / "ui.db"),
            "principals": [
                Principal.model_validate({"name": "operator", "key": "test-only-secret-123"})
            ],
        }
    )
    with TestClient(create_app(cfg, default_policy)) as client:
        for route in (
            "/",
            "/assets/styles.css",
            "/assets/app.js",
            "/assets/theme.js",
            "/assets/icons.js",
            "/static/fonts/ibm-plex-sans-latin-400-normal.woff2",
            "/static/fonts/source-serif-4-latin-600-normal.woff2",
            "/static/fonts/ibm-plex-mono-latin-400-normal.woff2",
        ):
            response = client.get(route)
            assert response.status_code == 200, route
