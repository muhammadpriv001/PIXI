from __future__ import annotations

import shutil
import subprocess
from typing import Any

REQUIRED_SERVICES = [
    "calendar-json.googleapis.com",  # Google Calendar API
    "gmail.googleapis.com",          # Gmail API
]


def gcloud_available() -> bool:
    return bool(shutil.which("gcloud"))


def enable_with_gcloud(project_id: str) -> tuple[bool, str]:
    if not gcloud_available():
        return False, "gcloud not found"
    cmd = ["gcloud", "services", "enable", *REQUIRED_SERVICES, "--project", project_id]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "gcloud enable failed")[:1000]
    return True, (proc.stdout or "enabled")[:1000]


def verify_with_gcloud(project_id: str) -> tuple[bool, list[str]]:
    if not gcloud_available():
        return False, []
    proc = subprocess.run(
        ["gcloud", "services", "list", "--enabled", "--project", project_id, "--format=value(config.name)"],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        return False, []
    enabled = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    missing = [s for s in REQUIRED_SERVICES if s not in enabled]
    return len(missing) == 0, missing


def enable_with_browser(page: Any, project_id: str | None = None) -> str:
    # Fallback: open each API library page and ask user to click Enable.
    # We do not click blindly because UI varies.
    base = "https://console.cloud.google.com/apis/library/"
    for svc in REQUIRED_SERVICES:
        url = base + svc + (f"?project={project_id}" if project_id else "")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception:
            try:
                page.goto(url)
            except Exception as e:
                print("Open this URL manually:", url, e)
    return "Opened API library pages. Enable each API if not already enabled."
