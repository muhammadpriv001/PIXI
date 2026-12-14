"""Semi-automated Google OAuth setup for PIXI (localhost).

What it does:
- Opens Google Cloud Console in a browser (your signed-in profile if you point to it).
- Walks you through the exact pages needed.
- Automates navigation and tries to click obvious actions where safe.
- YOU confirm sensitive steps (login/consent/project creation).

Prereqs:
  pip install playwright
  playwright install chromium

Run:
  python pixi/scripts/connect_google.py

Optional (use your existing Chrome profile so you're already signed in):
  set CHROME_USER_DATA_DIR=%LOCALAPPDATA%\Google\Chrome\User Data
  set CHROME_PROFILE_DIR=Default
  python pixi/scripts/connect_google.py

After you get Client ID + Secret, this script can save them into PIXI automatically.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

REDIRECT_URI = "http://127.0.0.1:8765/api/google/callback"
PIXI_API = "http://127.0.0.1:8765"
PROJECT_NAME = "PIXI Local Assistant"


def pause(msg: str) -> None:
    input(f"\n[CONFIRM] {msg}\nPress Enter to continue...")


def save_to_pixi(client_id: str, client_secret: str) -> None:
    # PIXI DB stores settings; easiest is to hit local config endpoint if server is up.
    payload = json.dumps({"client_id": client_id, "client_secret": client_secret}).encode("utf-8")
    req = urllib.request.Request(
        PIXI_API + "/api/google/config",
        data=payload,
        headers={"Content-Type": "application/json", "X-Pixi-Token": ""},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            print("Saved to PIXI:", r.read().decode("utf-8", errors="replace")[:300])
    except Exception as e:
        print("Could not auto-save to PIXI (server may be locked/running with auth). Save in PIXI Settings instead.")
        print("Reason:", e)


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("Playwright is not installed.")
        print("Run: pip install playwright && playwright install chromium")
        return 1

    user_data_dir = os.environ.get("CHROME_USER_DATA_DIR", "").strip()
    profile_dir = os.environ.get("CHROME_PROFILE_DIR", "Default").strip()

    with sync_playwright() as p:
        if user_data_dir:
            context = p.chromium.launch_persistent_context(
                user_data_dir,
                channel="chrome",
                headless=False,
                args=[f"--profile-directory={profile_dir}"],
            )
            page = context.pages[0] if context.pages else context.new_page()
        else:
            browser = p.chromium.launch(headless=False)
            context = browser.new_context()
            page = context.new_page()

        print("\nPIXI Google setup helper")
        print("Redirect URI to use:", REDIRECT_URI)
        print("This script will open the right Google Cloud pages. You confirm each sensitive action.")

        # 1) Project creation / selection
        page.goto("https://console.cloud.google.com/projectcreate", wait_until="domcontentloaded")
        pause("If asked, sign in to your Google account. Then create/select a project (name like 'PIXI Local Assistant'). Confirm when project is ready.")

        # 2) Enable APIs
        for api_name, url in [
            ("Google Calendar API", "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"),
            ("Gmail API", "https://console.cloud.google.com/apis/library/gmail.googleapis.com"),
        ]:
            page.goto(url, wait_until="domcontentloaded")
            print(f"\nOpened {api_name} page.")
            pause(f"Click ENABLE for {api_name} if it is not enabled. Confirm when done.")

        # 3) OAuth consent screen
        page.goto("https://console.cloud.google.com/apis/credentials/consent", wait_until="domcontentloaded")
        pause("Configure OAuth consent screen (External is fine for personal use). Add yourself as Test User. Save. Confirm when done.")

        # 4) Create OAuth client
        page.goto("https://console.cloud.google.com/apis/credentials/oauthclient", wait_until="domcontentloaded")
        print("\nOn the Create OAuth client page:")
        print(" - Application type: Desktop app (recommended) or Web application")
        print(f" - If Web app, add Authorized redirect URI: {REDIRECT_URI}")
        print(" - Name: PIXI Local")
        pause("Create the OAuth client. If using Web app type, make sure the redirect URI above is added. Confirm when client is created.")

        # 5) Credentials page
        page.goto("https://console.cloud.google.com/apis/credentials", wait_until="domcontentloaded")
        pause("Open the created OAuth client and copy the Client ID and Client Secret. Confirm when you have them.")

        client_id = input("Paste Client ID: ").strip()
        client_secret = input("Paste Client Secret: ").strip()
        if client_id and client_secret:
            save_to_pixi(client_id, client_secret)
            print("\nNow open PIXI Settings -> Google account and click Connect Google (or use the setup screen).")
            print("Complete the Google consent in browser; PIXI will store the token locally.")
        else:
            print("No credentials pasted. You can paste them in PIXI Settings later.")

        pause("All done. Close browser?")
        context.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
