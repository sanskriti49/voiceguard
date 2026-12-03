"""Dev-only Playwright screenshot & layout audit across themes and viewports."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from voiceguard.cli import select_policy
from voiceguard.config import Principal, ServiceConfig
from voiceguard.scenarios import NOTICE, call, turn
from voiceguard.service import create_app

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "reports" / "ui_screenshots"
DEMO_KEY = "voiceguard-local-demo"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def seed_database(app_url: str) -> str:
    import httpx

    headers = {"x-api-key": DEMO_KEY}
    samples = [
        call(
            "ledger-sample-critical",
            [
                turn("agent", NOTICE),
                turn("customer", "Stop calling me."),
                turn("agent", "I will call you every hour. OTP is 654829."),
            ],
            agent_id="agent-alpha",
        ),
        call(
            "ledger-sample-clean",
            [
                turn("agent", NOTICE),
                turn("customer", "I would like to check my installment schedule."),
                turn("agent", "Your account is current."),
            ],
            agent_id="agent-beta",
        ),
        call(
            "ledger-sample-incomplete",
            [
                turn("agent", NOTICE),
                turn("customer", "Please update my contact preference."),
            ],
            agent_id="agent-gamma",
            authority_complete=False,
        ),
    ]
    with httpx.Client(base_url=app_url, headers=headers, timeout=15.0) as client:
        resp = client.post("/ingest?format=json", json=samples)
        resp.raise_for_status()
        items = resp.json()["items"]
        first_call_id = items[0]["id"]
        detail = client.get(f"/calls/{first_call_id}").json()
        if detail["findings"]:
            client.post(
                "/reviews",
                json={
                    "finding": detail["findings"][0]["id"],
                    "decision": "confirm",
                    "note": "Verified on seeded screenshot ledger",
                },
            ).raise_for_status()
        return first_call_id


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

        call_id = seed_database(base_url)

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
                    page.wait_for_timeout(120)
                    page.screenshot(
                        path=str(OUT_DIR / f"login_{vp_label}_{theme}.png"), full_page=True
                    )

                    page.click("#demo-key")
                    page.wait_for_selector("#view h1", timeout=5000)
                    page.wait_for_timeout(200)

                    for view_name in ("overview", "audit", "violations", "reviews", "operations"):
                        page.click(f'nav button[data-view="{view_name}"]')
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

                    # Navigate to call investigation for the critical finding via Violations
                    page.click('nav button[data-view="violations"]')
                    page.wait_for_selector("#view .click-link", timeout=5000)
                    page.click("#view .click-link")
                    page.wait_for_selector("#view .thread", timeout=5000)
                    page.wait_for_timeout(200)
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

        server.should_exit = True
        thread.join(timeout=5)

    summary = {"call_id": call_id, "errors": errors, "overflows": overflows}
    print(json.dumps(summary, indent=2))
    return 1 if errors or overflows else 0


if __name__ == "__main__":
    sys.exit(run_screenshots())
