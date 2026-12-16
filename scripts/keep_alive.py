"""Keep the Georgia Power Flow Monitor app awake on Streamlit Community Cloud.

Community Cloud puts an app to sleep after 12 hours without traffic. Commits and plain
HTTP requests do not count as traffic: a visit only counts when a browser opens a
Streamlit session. This script opens the app in a headless Chromium browser, clicks
the wake-up button if the app is asleep, and confirms the app has loaded.

It is run every 6 hours by .github/workflows/keep_alive.yml. It exits with code 1 if
the app cannot be confirmed as loaded, so a failed run doubles as an uptime alert
(GitHub emails the repository owner when a scheduled workflow fails).

Requires Playwright, installed only in the workflow (never in requirements.txt, which
Streamlit Cloud installs on every deploy):
    pip install playwright
    python -m playwright install chromium

Usage:
    python scripts/keep_alive.py
    python scripts/keep_alive.py --url https://geopowerflow.streamlit.app --screenshot failure.png
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

logger = logging.getLogger(__name__)

APP_URL: str = "https://geopowerflow.streamlit.app"
DEFAULT_SCREENSHOT: Path = Path("keep_alive_failure.png")

# Text of the button on Community Cloud's "This app has gone to sleep" page.
WAKE_BUTTON_TEXT: re.Pattern[str] = re.compile(r"get this app back up", re.IGNORECASE)
# Present once the Streamlit app itself has rendered. On *.streamlit.app the app runs
# inside an iframe, so this is searched for in every frame of the page.
APP_READY_SELECTOR: str = '[data-testid="stAppViewContainer"]'
# Shown by Streamlit when the script raises an uncaught exception.
APP_ERROR_SELECTOR: str = '[data-testid="stException"]'

PAGE_LOAD_TIMEOUT_MS: int = 60_000
WAKE_BUTTON_WAIT_S: float = 15.0
APP_READY_TIMEOUT_S: float = 240.0  # waking a sleeping app can take a few minutes
SESSION_HOLD_S: float = 20.0  # keep the session open so the visit registers
POLL_INTERVAL_S: float = 2.0


def selector_in_any_frame(page: Page, selector: str) -> bool:
    """Return True if any frame of the page (main document or iframe) contains selector."""
    for frame in page.frames:
        try:
            if frame.locator(selector).count() > 0:
                return True
        except PlaywrightError:
            # A frame can detach while it is being searched (e.g. during a reload).
            continue
    return False


def click_wake_button(page: Page, wait_s: float = WAKE_BUTTON_WAIT_S) -> bool:
    """Click the Community Cloud wake-up button if it appears within wait_s seconds.

    Returns True if the button was found and clicked, False if the app was not asleep.
    """
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if selector_in_any_frame(page, APP_READY_SELECTOR):
            return False
        for frame in page.frames:
            try:
                button = frame.get_by_role("button", name=WAKE_BUTTON_TEXT)
                if button.count() > 0 and button.first.is_visible():
                    button.first.click()
                    return True
            except PlaywrightError:
                continue
        time.sleep(POLL_INTERVAL_S)
    return False


def wait_for_app(page: Page, timeout_s: float = APP_READY_TIMEOUT_S) -> bool:
    """Wait until the Streamlit app has rendered. Returns False on timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if selector_in_any_frame(page, APP_READY_SELECTOR):
            return True
        time.sleep(POLL_INTERVAL_S)
    return False


def check_app(url: str, screenshot_path: Path) -> bool:
    """Open the app, wake it if asleep, and confirm it loaded without an app error.

    Saves a screenshot to screenshot_path if the check fails.
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        ok = False
        try:
            logger.info("Opening %s", url)
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)

            if click_wake_button(page):
                logger.info("App was asleep; clicked the wake-up button.")
            else:
                logger.info("No wake-up button found; waiting for the app to load.")

            if not wait_for_app(page):
                logger.error("App did not load within %.0f s.", APP_READY_TIMEOUT_S)
            else:
                logger.info("App loaded; holding the session for %.0f s.", SESSION_HOLD_S)
                time.sleep(SESSION_HOLD_S)
                if selector_in_any_frame(page, APP_ERROR_SELECTOR):
                    logger.error("App loaded but shows an error on its first page.")
                else:
                    ok = True
        except PlaywrightError as exc:
            logger.error("Browser error while checking the app: %s", exc)
        finally:
            if not ok:
                try:
                    page.screenshot(path=str(screenshot_path), full_page=True)
                    logger.info("Saved failure screenshot to %s", screenshot_path)
                except PlaywrightError as exc:
                    logger.warning("Could not save screenshot: %s", exc)
            browser.close()
    return ok


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Wake the Streamlit app and confirm it loads.")
    parser.add_argument("--url", default=APP_URL, help=f"App URL (default: {APP_URL})")
    parser.add_argument(
        "--screenshot",
        type=Path,
        default=DEFAULT_SCREENSHOT,
        help=f"Where to save a screenshot if the check fails (default: {DEFAULT_SCREENSHOT})",
    )
    return parser.parse_args()


def main() -> int:
    """Run the check and return a process exit code (0 = app is up, 1 = not)."""
    args = parse_args()
    if check_app(args.url, args.screenshot):
        logger.info("OK: app is awake.")
        return 0
    logger.error("FAILED: app could not be confirmed as awake.")
    return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(main())
