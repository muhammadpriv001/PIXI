from __future__ import annotations

from typing import Any


def page_has_text(page: Any, text: str) -> bool:
    try:
        return page.get_by_text(text, exact=False).first.is_visible(timeout=1000)
    except Exception:
        return False


def is_signed_in(page: Any) -> bool:
    url = (getattr(page, "url", "") or "")
    if "accounts.google.com" in url and "signin" in url:
        return False
    return "accounts.google.com/signin" not in url


def needs_user_action(page: Any) -> str | None:
    url = (getattr(page, "url", "") or "")
    if "accounts.google.com/signin" in url:
        return "Sign in to your Google account in the opened browser, then press Resume."
    if "challenge" in url or "two-step" in url.lower():
        return "Complete Google security verification (2FA/CAPTCHA) in the browser, then press Resume."
    try:
        if page_has_text(page, "Terms of Service") or page_has_text(page, "Agree and continue"):
            return "Review and accept the Google terms/consent screen in the browser yourself, then press Resume."
    except Exception:
        pass
    return None
