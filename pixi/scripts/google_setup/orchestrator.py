from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
import webbrowser

try:
    from . import state
except Exception:
    import state  # type: ignore

PIXI_API = "http://127.0.0.1:8765"
REDIRECT_URI = "http://127.0.0.1:8765/api/google/callback"
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/contacts.readonly",
]

STEPS = [
    {
        "id": "project",
        "title": "Create / select Google Cloud project",
        "url": "https://console.cloud.google.com/projectcreate",
        "instructions": [
            "Sign in with the Google account you want PIXI to use (if asked).",
            "Project name: PIXI Assistant",
            "Click Create.",
            "Wait until the project is created/selected.",
        ],
    },
    {
        "id": "calendar_api",
        "title": "Enable Google Calendar API",
        "url": "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
        "instructions": [
            "Make sure the PIXI Assistant project is selected at the top.",
            "Click ENABLE (or leave it if already enabled).",
        ],
    },
    {
        "id": "gmail_api",
        "title": "Enable Gmail API",
        "url": "https://console.cloud.google.com/apis/library/gmail.googleapis.com",
        "instructions": [
            "Make sure the same project is selected.",
            "Click ENABLE (or leave it if already enabled).",
        ],
    },
    {
        "id": "people_api",
        "title": "Enable People API (Google Contacts)",
        "url": "https://console.cloud.google.com/apis/library/people.googleapis.com",
        "instructions": [
            "Make sure the same project is selected.",
            "Click ENABLE (or leave it if already enabled).",
            "This lets PIXI read your Google Contacts names, phone numbers and emails "
            "so it can resolve \"message Ali\" to the right WhatsApp contact.",
        ],
    },
    {
        "id": "consent",
        "title": "Configure OAuth consent screen",
        "url": "https://console.cloud.google.com/apis/credentials/consent",
        "instructions": [
            "Choose External (for a normal personal Gmail account) if prompted.",
            "App name: PIXI Assistant",
            "User support email: your Google email",
            "Developer contact email: your Google email",
            "Save and continue.",
            "Scopes: add these (or continue and add later as needed):",
            *[f"  - {s}" for s in SCOPES],
            "Make sure the Contacts scope https://www.googleapis.com/auth/contacts.readonly is included "
            "so PIXI can read your Google contacts.",
            "If app is in Testing, add your own Google email as a Test user.",
            "Save.",
        ],
    },
    {
        "id": "oauth_client",
        "title": "Create OAuth client (Web application)",
        "url": "https://console.cloud.google.com/apis/credentials/oauthclient",
        "instructions": [
            "Application type: Web application",
            "Name: PIXI Local OAuth",
            f"Authorized redirect URI: {REDIRECT_URI}",
            "Click Create.",
            "Copy the Client ID and Client Secret shown after creation.",
        ],
    },
]


def _pixi_post(path: str, body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(PIXI_API + path, data=data, headers={"Content-Type": "application/json", "X-Pixi-Token": ""}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def _pixi_get(path: str) -> dict:
    req = urllib.request.Request(PIXI_API + path, headers={"X-Pixi-Token": ""})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def print_step(i: int, step: dict) -> None:
    print(f"\n=== Step {i}/{len(STEPS)}: {step['title']} ===")
    print(f"URL: {step['url']}")
    for line in step["instructions"]:
        print(f" - {line}")


def run() -> int:
    state.set_stage("start", "Guided Google setup started.", status="running", needs_user_action=True,
                    action="Follow the steps shown in the helper window.")
    print("PIXI Google setup (guided)")
    print("This opens the required Google Console tabs and shows what to fill/click.")
    print(f"Redirect URI (use exactly): {REDIRECT_URI}")

    for i, step in enumerate(STEPS, start=1):
        state.set_stage(step["id"], f"Step {i}/{len(STEPS)}: {step['title']}", status="running", needs_user_action=True,
                        action=step["title"])
        print_step(i, step)
        try:
            webbrowser.open(step["url"])
        except Exception as e:
            print("Could not open browser automatically. Open the URL manually.", e)
        input("\nPress Enter after completing this step...")

    print("\n=== Final: Save credentials in PIXI ===")
    client_id = input("Paste Client ID: ").strip()
    client_secret = input("Paste Client Secret: ").strip()
    if not client_id or not client_secret:
        state.set_stage("credentials", "Client ID/Secret missing.", status="error", error="missing credentials")
        print("Missing credentials. You can paste them in PIXI Settings.")
        return 1

    try:
        _pixi_post("/api/google/config", {"client_id": client_id, "client_secret": client_secret})
        print("Saved Client ID/Secret to PIXI.")
    except Exception as e:
        state.set_stage("save", "Could not save to PIXI. Save manually in Settings.", status="error", error=str(e))
        print("Could not save to PIXI automatically:", e)
        print("Paste the values in PIXI Settings -> Google account.")

    print("\n=== Connect your Google account ===")
    print("PIXI will open the Google consent URL. Sign in and approve access.")
    try:
        res = _pixi_get("/api/google/connect")
        url = res.get("url")
        if url:
            webbrowser.open(url)
            print("Opened consent URL.")
        else:
            print("Could not get consent URL:", res)
    except Exception as e:
        print("Could not start connect automatically:", e)
        print("Open PIXI Settings and click Connect.")

    state.set_stage("done", "Guided setup finished. Complete Google consent if opened.", status="done", needs_user_action=False)
    print("\nDone (guided). If you approved consent, PIXI should be connected.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    if args.status:
        print(json.dumps(state.load(), ensure_ascii=False, indent=2))
        return 0
    if args.reset:
        state.save(state._default())
        print("reset")
        return 0
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
