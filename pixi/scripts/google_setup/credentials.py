from __future__ import annotations

import json
import re
import urllib.request
from typing import Any

REDIRECT_URI = "http://127.0.0.1:8765/api/google/callback"
PIXI_API = "http://127.0.0.1:8765"


def open_create_client(page: Any, project_id: str | None = None) -> str:
    url = "https://console.cloud.google.com/apis/credentials/oauthclient"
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
        "Create OAuth client opened. Choose 'Web application' (to match PIXI's existing localhost callback flow). "
        f"Name: 'PIXI Local OAuth'. Add Authorized redirect URI: {REDIRECT_URI}. "
        "Create it, then leave the created client details visible (or copy ID/secret). Press Resume."
    )


def try_extract(page: Any) -> dict[str, str]:
    # Best-effort extraction from visible page text; Google UI changes often.
    result = {"client_id": "", "client_secret": ""}
    try:
        body = page.content()
    except Exception:
        return result
    m = re.search(r"([0-9]+-[a-z0-9\-]+\.apps\.googleusercontent\.com)", body)
    if m:
        result["client_id"] = m.group(1)
    # Secret patterns are variable; avoid false positives. Look for common label-near-value patterns.
    m2 = re.search(r"(GOCSPX-[A-Za-z0-9_\-]+)", body)
    if m2:
        result["client_secret"] = m2.group(1)
    return result


def save_to_pixi(client_id: str, client_secret: str) -> tuple[bool, str]:
    payload = json.dumps({"client_id": client_id.strip(), "client_secret": client_secret.strip()}).encode("utf-8")
    req = urllib.request.Request(
        PIXI_API + "/api/google/config",
        data=payload,
        headers={"Content-Type": "application/json", "X-Pixi-Token": ""},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return True, r.read().decode("utf-8", errors="replace")[:500]
    except Exception as e:
        return False, str(e)