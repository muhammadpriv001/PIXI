from __future__ import annotations

import os
import shutil
import webbrowser
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright


def find_chrome() -> str | None:
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google/Chrome/Application/chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google/Chrome/Application/chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google/Chrome/Application/chrome.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return shutil.which("chrome") or shutil.which("google-chrome")


def default_user_data_dir() -> str:
    return str(Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data")


class SystemBrowserPage:
    """Fallback: opens URLs in the user's already-opened/default Chrome profile."""

    def __init__(self) -> None:
        self.url = ""

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> None:
        self.url = url
        webbrowser.open(url)

    def content(self) -> str:
        return ""

    def get_by_text(self, *args: Any, **kwargs: Any):
        raise RuntimeError("not supported in system browser mode")

class SystemBrowserContext:
    def close(self) -> None:
        return None


def launch(playwright: Any):
    # Prefer system browser so it opens tabs in the already-opened Chrome profile.
    mode = os.environ.get("PIXI_GOOGLE_BROWSER", "system").strip().lower()
    user_data_dir = os.environ.get("CHROME_USER_DATA_DIR", "").strip()
    profile_dir = os.environ.get("CHROME_PROFILE_DIR", "Default").strip()
    chrome = find_chrome()

    if mode == "system" or not user_data_dir:
        return SystemBrowserContext(), SystemBrowserPage(), {"mode": "system-browser", "note": "Opens tabs in your default/already-open Chrome profile."}

    # Explicit Playwright persistent profile mode
    context = playwright.chromium.launch_persistent_context(
        user_data_dir,
        channel="chrome" if chrome else None,
        headless=False,
        args=[f"--profile-directory={profile_dir}"],
    )
    page = context.pages[0] if context.pages else context.new_page()
    page.set_default_timeout(60000)
    return context, page, {"mode": "persistent-profile", "user_data_dir": user_data_dir, "profile_dir": profile_dir}
