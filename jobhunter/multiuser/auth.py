"""Google sign-in (OpenID Connect, authorization-code flow with PKCE) and emails for sign-up / password reset.

Google sign-in needs a free OAuth client from Google Cloud Console (APIs & Services → Credentials →
Create OAuth client ID → Web application), with the redirect URI  <MULTI_PUBLIC_URL>/auth/google/callback.
Put its id and secret in .env as GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET. Without them the Google button
is simply not shown and email sign-in still works.

The ID token is read from Google's token endpoint over HTTPS with our client secret, which is how Google's
OpenID Connect guide says it may be trusted without checking its signature; issuer, audience, expiry, nonce
and email_verified are still checked.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode

log = logging.getLogger("jobhunter")
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


def public_url() -> str:
    """The address users open (never taken from the request's Host header, which a client can fake)."""
    return os.environ.get("MULTI_PUBLIC_URL", "http://localhost:8080").rstrip("/")


def google_enabled() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))


def google_start() -> tuple[str, dict]:
    """The Google URL to send the browser to, and the state to keep in a short signed cookie."""
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urlencode({
        "client_id": os.environ["GOOGLE_CLIENT_ID"], "redirect_uri": public_url() + "/auth/google/callback",
        "response_type": "code", "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account",
    })
    return f"{AUTH_URL}?{query}", {"state": state, "nonce": nonce, "verifier": verifier}


def _claims(id_token: str) -> dict:
    payload = id_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def check_claims(claims: dict, nonce: str) -> dict:
    """Who signed in: {'sub', 'email', 'name'}. Raises ValueError when anything does not fit."""
    if claims.get("iss") not in ISSUERS:
        raise ValueError("token not from Google")
    if claims.get("aud") != os.environ.get("GOOGLE_CLIENT_ID"):
        raise ValueError("token for another app")
    if float(claims.get("exp", 0)) < time.time():
        raise ValueError("token expired")
    if claims.get("nonce") != nonce:
        raise ValueError("sign-in not started here")
    if not claims.get("email") or claims.get("email_verified") not in (True, "true"):
        raise ValueError("Google account without a verified email")
    return {"sub": str(claims["sub"]), "email": claims["email"].lower(), "name": claims.get("name", "")}


def google_finish(code: str, kept: dict, http=None) -> dict:
    import httpx
    http = http or httpx
    resp = http.post(TOKEN_URL, data={
        "code": code, "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"], "code_verifier": kept["verifier"],
        "redirect_uri": public_url() + "/auth/google/callback", "grant_type": "authorization_code",
    }, timeout=15)
    if resp.status_code != 200:
        raise ValueError(f"Google refused the sign-in ({resp.status_code})")
    return check_claims(_claims(resp.json()["id_token"]), kept["nonce"])


# --------------------------------------------------------------------------- emails
def outbox_file() -> Path:
    from ..config import ROOT
    return Path(os.environ.get("MULTI_KEY_DIR", ROOT / "data" / "multi")) / "outbox.log"


def send_mail(to: str, subject: str, body: str, sender: str = "", password: str = "") -> bool:
    """Send from the service's mailbox (MULTI_MAIL_FROM + MULTI_MAIL_PASSWORD, a Gmail app password).
    Not set up (laptop trial): the email is written to data/multi/outbox.log so the admin can pass it on."""
    if not (sender and password):                      # the admin page's mailbox wins; else the .env one
        sender = os.environ.get("MULTI_MAIL_FROM", "")
        password = os.environ.get("MULTI_MAIL_PASSWORD", "")
    password = password.replace(" ", "")
    if not (sender and password):
        path = outbox_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M')} to {to}: {subject}\n{body}\n\n")
        log.info("Email to %s written to %s (no mailbox set up)", to, path)
        return False
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL(os.environ.get("MULTI_MAIL_HOST", "smtp.gmail.com"), 465, timeout=20) as smtp:
            smtp.login(sender, password)
            smtp.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.warning("Could not email %s: %s", to, exc)
        return False
