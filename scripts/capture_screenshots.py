"""Capture dashboard screenshots into docs/screenshots/ (the dashboard must be running on :8501).

    python scripts/capture_screenshots.py [--base http://127.0.0.1:8501] [--only 01-overview ...]

Uses Playwright's Chromium. If the bundled browser is missing, set PW_CHROMIUM=/path/to/chrome.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
PAGES = [
    ("01-overview", "", 7),
    ("02-incident-simulator", "simulator", 4),
    ("03-ai-investigation", "investigation", 6),
    ("04-live-logs", "logs", 6),
    ("05-incident-history", "history", 5),
    ("06-evaluation", "evaluation", 6),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8501")
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    launch = {"args": ["--no-sandbox"]}
    if os.environ.get("PW_CHROMIUM"):
        launch["executable_path"] = os.environ["PW_CHROMIUM"]
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        for name, path, wait in PAGES:
            if a.only and name not in a.only:
                continue
            page.goto(f"{a.base}/{path}", wait_until="networkidle")
            time.sleep(wait)
            errors = page.locator('[data-testid="stException"]').count()
            page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
            print(f"{name}: saved ({f'{errors} exceptions on page' if errors else 'no exceptions'})")
        browser.close()


if __name__ == "__main__":
    main()
