from __future__ import annotations

import re
import time
from typing import Any

PROJECT_NAME = "PIXI Assistant"


def get_current_project_id(page: Any) -> str | None:
    url = page.url or ""
    m = re.search(r"[?&]project=([a-z0-9\-:]+)", url)
    if m:
        return m.group(1)
    return None


def ensure_project(page: Any) -> tuple[str | None, str]:
    """Returns (project_id_or_none, message). May require user action."""
    page.goto("https://console.cloud.google.com/welcome", wait_until="domcontentloaded")
    time.sleep(2)
    pid = get_current_project_id(page)
    if pid:
        return pid, f"Using currently selected Google Cloud project: {pid}"

    # Try project picker / create page
    page.goto("https://console.cloud.google.com/projectcreate", wait_until="domcontentloaded")
    return None, (
        "No active project detected. Please create/select a Google Cloud project in the opened browser "
        f"(suggested name: '{PROJECT_NAME}'), then press Resume. PIXI will not create a project silently in an unexpected account."
    )