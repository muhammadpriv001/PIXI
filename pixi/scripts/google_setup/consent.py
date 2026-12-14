from __future__ import annotations

from typing import Any

APP_NAME = "PIXI Assistant"


def configure_consent(page: Any, project_id: str | None = None) -> str:
    url = "https://console.cloud.google.com/apis/credentials/consent"
    if project_id:
        url += f"?project={project_id}"
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except Exception:
        try:
            page.goto(url)
        except Exception as e:
            print("Open this URL manually:", url, e)
    return (
        "OAuth consent screen opened. Confirm/configure: App name 'PIXI Assistant', External (for personal accounts), "
        "add yourself as test user if required, and save. Add scopes later if prompted. "
        "Do not publish/verify unless you intend to. Press Resume when saved."
    )