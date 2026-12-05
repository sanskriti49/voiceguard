"""Dev-only Playwright verification & screenshot capture across themes and viewports."""

from __future__ import annotations

import argparse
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
            await document.fonts.load('400 14px "IBM Plex Sans"');
            await document.fonts.load('400 14px "IBM Plex Mono"');
            await document.fonts.load('400 14px "Source Serif 4"');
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


def verify_behavioral_flows(base_url: str, channel: str | None) -> None:
    """Exercise a first audit, authoritative-input validation and review."""
    from playwright.sync_api import expect

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=channel)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(base_url)
        page.locator("#demo-key").click()
        expect(page.locator("#view h1")).to_have_text("Run an audit")
        verify_fonts_loaded(page, "first audit")

        run = page.get_by_role("button", name="Run audit", exact=True)
        run.click()
        expect(page.get_by_role("alert")).to_contain_text("at least one conversation turn")
        page.get_by_label("Text for turn 1").fill(
            "I am an AI assistant. This call is being recorded."
        )
        page.get_by_label("Text for turn 2").fill("Stop calling me.")
        page.get_by_role("button", name="Add turn").click()
        expect(page.get_by_label("Speaker for turn 3")).to_have_value("agent")
        page.get_by_label("Text for turn 3").fill("Please pay today.")
        with page.expect_response(lambda res: "/ingest?format=json" in res.url) as pending:
            run.click()
        response = pending.value
        body = response.request.post_data_json
        assert body["authority_complete"] is False and "account" not in body
        assert all(event["kind"] == "turn" for event in body["events"])
        assert response.json()["items"][0]["status"] == "VIOLATION"
        page.get_by_role("button", name="Inspect audit", exact=True).click()
        expect(page.locator(".call-status")).to_contain_text("Incomplete")
        optout = page.locator(".finding").filter(has_text="HONOR_OPTOUT")
        optout.get_by_role("button", name="Go to event 3").click()
        expect(page.locator(".evidence-timeline article").nth(2)).to_be_focused()
        page.get_by_text("Review evidence", exact=True).first.click()
        page.get_by_role("button", name="Confirm violation", exact=True).click()
        expect(page.locator("#feedback")).to_contain_text("Review saved")

        page.locator('nav button[data-view="audit"]').click()
        page.get_by_text("Structured JSON", exact=True).click()
        page.locator("#audit-paste").fill('{"events": [{"role": "agent", "text": "hello"}]}')
        run.click()
        expect(page.get_by_role("alert")).to_contain_text("call_id")
        page.get_by_text("Try synthetic data", exact=True).click()
        page.get_by_role("button", name="Audit 300 sample calls").click()
        expect(page.get_by_text("Committed calls", exact=True)).to_be_visible(timeout=90_000)

        page.locator('nav button[data-view="overview"]').click()
        page.locator(".kpi-explain-btn").first.click()
        expect(page.locator(".kpi-explain").first).to_be_visible()
        browser.close()


def run_screenshots(output: Path, model: Path | None, channel: str | None) -> int:
    output.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory() as tmp:
        cfg = ServiceConfig.model_validate(
            {
                "database": str(Path(tmp) / "screenshot.sqlite3"),
                "model": str(model.resolve()) if model else None,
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
            verify_behavioral_flows(base_url, channel)

            errors: list[str] = []
            overflows: list[str] = []

            with sync_playwright() as p:
                browser = p.chromium.launch(channel=channel)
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
                                errors.append(
                                    f"[{v}/{t}] console.{msg.type} {msg.location['url']}: {msg.text}"
                                )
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
                                path=str(output / f"{view_name}_{vp_label}_{theme}.png"),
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
                            path=str(output / f"call_{vp_label}_{theme}.png"),
                            full_page=True,
                        )

                        context.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)

    summary = {"errors": errors, "overflows": overflows, "output_dir": str(output)}
    print(json.dumps(summary, indent=2))
    return 1 if errors or overflows else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT_DIR)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--channel")
    args = parser.parse_args()
    sys.exit(run_screenshots(args.output, args.model, args.channel))
