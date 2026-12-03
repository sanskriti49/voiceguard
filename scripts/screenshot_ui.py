"""Dev-only Playwright verification & screenshot capture across themes and viewports."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, sync_playwright

from voiceguard.cli import select_policy
from voiceguard.config import Principal, ServiceConfig
from voiceguard.service import create_app

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "screenshots"
DEMO_KEY = "voiceguard-local-demo"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def verify_fonts_loaded(page: Page, context_label: str) -> None:
    loaded = page.evaluate(
        """async () => {
            await document.fonts.ready;
            return [...document.fonts].map(f => ({
                family: f.family.replaceAll('"', ''),
                weight: String(f.weight),
                status: f.status
            }));
        }"""
    )
    families = {entry["family"]: entry["status"] for entry in loaded if entry["status"] == "loaded"}
    for required in ("Source Serif 4", "IBM Plex Sans", "IBM Plex Mono"):
        if required not in families:
            raise AssertionError(f"[{context_label}] Font {required!r} failed to load: {loaded}")


def verify_behavioral_flows(base_url: str) -> None:
    """Verify Home empty->demo->reviewed checklist, /policy/summary match, and Audit validation."""
    import httpx

    with httpx.Client(base_url=base_url, headers={"x-api-key": DEMO_KEY}, timeout=15.0) as client:
        policy_summary = client.get("/policy/summary").json()

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
        page = context.new_page()
        page.goto(base_url, wait_until="networkidle")
        page.click("#demo-key")
        page.wait_for_selector("#view h1", timeout=5000)
        verify_fonts_loaded(page, "behavior/empty")

        # Store has 0 calls -> Home must be default landing page
        assert page.locator("#view h1").text_content() == "VoiceGuard"
        states = page.locator(".checklist-state").all_text_contents()
        assert len(states) == 4 and all(s.strip().upper() == "NOT DONE" for s in states), states

        # Test Light / Dark / System toggle updates theme and computed background
        page.click('[data-theme-choice="dark"]')
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        dark_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
        assert dark_bg == "rgb(14, 18, 22)", dark_bg
        page.click('[data-theme-choice="light"]')
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        light_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
        assert light_bg == "rgb(245, 242, 235)", light_bg

        # Rule list matches /policy/summary (all rules present across category details)
        rendered_rules = page.locator(".rule-item").count()
        assert rendered_rules == policy_summary["rule_count"], (
            f"Rule count mismatch: {rendered_rules} != {policy_summary['rule_count']}"
        )

        # Load 300 sample calls via Home primary button
        page.locator(".checklist-row button", has_text="Load 300 sample calls").click()
        page.wait_for_selector('.checklist-state[data-done="true"]', timeout=20000)
        states_after_load = page.locator(".checklist-state").all_text_contents()
        assert states_after_load[0].strip().upper() == "DONE", states_after_load

        # Run an audit validation error names the bad field
        page.click('nav button[data-view="audit"]')
        page.wait_for_selector("#view input[name='audit-mode']", timeout=5000)
        page.locator('input[name="audit-mode"][value="paste"]').check()
        page.fill("#audit-paste", '{"events": [{"role": "agent", "text": "hello"}]}')
        page.locator("#view button", has_text="Run audit").click()
        err_text = page.locator(".field-error").text_content() or ""
        assert "call_id" in err_text, f"Expected bad field 'call_id' in error: {err_text!r}"

        # Overview KPI "What's this?" toggles inline explanation
        page.click('nav button[data-view="overview"]')
        page.wait_for_selector(".kpi-explain-btn", timeout=5000)
        first_explain = page.locator(".kpi-explain").first
        assert first_explain.is_hidden()
        page.locator(".kpi-explain-btn").first.click()
        assert not first_explain.is_hidden()

        # Review one finding via Review queue -> Call investigation
        page.click('nav button[data-view="reviews"]')
        page.wait_for_selector("#view .click-link", timeout=5000)
        page.locator("#view .click-link").first.click()
        page.wait_for_selector(".breadcrumb", timeout=5000)
        assert "Violations" in (page.locator(".breadcrumb").text_content() or "")
        page.locator(".finding button", has_text="Confirm violation").first.click()
        page.wait_for_selector("#feedback:not([hidden])", timeout=5000)

        # Home checklist now shows Load demo calls, Open a flagged call, and Review one finding as Done
        page.click('nav button[data-view="home"]')
        page.wait_for_selector(".checklist-state", timeout=5000)
        states_after_review = page.locator(".checklist-state").all_text_contents()
        assert all(s.strip().upper() == "DONE" for s in states_after_review[:3]), (
            states_after_review
        )
        context.close()
        browser.close()


def run_screenshots() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory() as tmp:
        cfg = ServiceConfig.model_validate(
            {
                "database": str(Path(tmp) / "screenshot.sqlite3"),
                "principals": [
                    Principal.model_validate(
                        {"name": "demo-operator", "key": DEMO_KEY, "role": "operator"}
                    )
                ],
            }
        )
        app = create_app(cfg, select_policy(None))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        import httpx

        for _ in range(50):
            try:
                if httpx.get(f"{base_url}/healthz", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("Server failed to start")

        try:
            verify_behavioral_flows(base_url)

            errors: list[str] = []
            overflows: list[str] = []

            with sync_playwright() as p:
                browser = p.chromium.launch()
                for viewport_width, viewport_height, vp_label in (
                    (1440, 900, "1440"),
                    (390, 844, "390"),
                ):
                    for theme in ("light", "dark"):
                        context = browser.new_context(
                            viewport={"width": viewport_width, "height": viewport_height},
                            color_scheme=theme,
                        )
                        page = context.new_page()
                        page.on(
                            "console",
                            lambda msg, t=theme, v=vp_label: (
                                errors.append(f"[{v}/{t}] console.{msg.type}: {msg.text}")
                                if msg.type == "error"
                                else None
                            ),
                        )
                        page.on(
                            "pageerror",
                            lambda exc, t=theme, v=vp_label: errors.append(
                                f"[{v}/{t}] pageerror: {exc}"
                            ),
                        )
                        page.on(
                            "response",
                            lambda res, t=theme, v=vp_label: (
                                errors.append(f"[{v}/{t}] HTTP {res.status} {res.url}")
                                if res.status >= 400
                                else None
                            ),
                        )

                        page.goto(base_url, wait_until="networkidle")
                        page.click(f'[data-theme-choice="{theme}"]')
                        page.click("#demo-key")
                        page.wait_for_selector("#view h1", timeout=5000)
                        page.wait_for_timeout(200)
                        verify_fonts_loaded(page, f"{vp_label}/{theme}")

                        for view_name in ("home", "audit", "overview"):
                            page.click(f'nav button[data-view="{view_name}"]')
                            page.wait_for_selector("#view h1", timeout=5000)
                            page.wait_for_timeout(250)
                            overflow = page.evaluate(
                                "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                            )
                            if overflow:
                                overflows.append(f"{view_name}_{vp_label}_{theme}")
                            page.screenshot(
                                path=str(OUT_DIR / f"{view_name}_{vp_label}_{theme}.png"),
                                full_page=True,
                            )

                        # Navigate to a flagged call detail via Violations
                        page.click('nav button[data-view="violations"]')
                        page.wait_for_selector("#view .click-link", timeout=5000)
                        page.locator("#view .click-link").first.click()
                        page.wait_for_selector("#view .thread", timeout=5000)
                        page.wait_for_timeout(250)
                        overflow = page.evaluate(
                            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                        )
                        if overflow:
                            overflows.append(f"call_{vp_label}_{theme}")
                        page.screenshot(
                            path=str(OUT_DIR / f"call_{vp_label}_{theme}.png"),
                            full_page=True,
                        )

                        context.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)

    summary = {"errors": errors, "overflows": overflows, "output_dir": str(OUT_DIR)}
    print(json.dumps(summary, indent=2))
    return 1 if errors or overflows else 0


if __name__ == "__main__":
    sys.exit(run_screenshots())
