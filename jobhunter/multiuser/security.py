"""Passwords, signed tokens (sessions, email links) and encrypted API keys.

- Passwords: scrypt (memory-hard; built into Python), never stored in plain text.
- Sessions: a signed cookie, so ANY copy of the web app can check it without shared memory. It carries the
  user's session_version: raising that number in the database logs the user out on every device.
- Email links (verify, reset password): signed, single-purpose, short-lived.
- API keys: encrypted with Fernet (AES + HMAC). The master key comes from MULTI_MASTER_KEY; on the laptop it
  is created once in data/multi/master.key. In the cloud it lives in Secret Manager / KMS.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path


def _key_file(name: str, make) -> bytes:
    from ..config import ROOT
    folder = Path(os.environ.get("MULTI_KEY_DIR", ROOT / "data" / "multi"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        path.write_bytes(make())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_bytes().strip()


def session_secret() -> bytes:
    value = os.environ.get("MULTI_SESSION_SECRET", "")
    return value.encode() if value else _key_file("session.key", lambda: secrets.token_hex(32).encode())


# --------------------------------------------------------------------------- passwords
SCRYPT = dict(n=2 ** 14, r=8, p=1)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return "scrypt${n}${r}${p}${salt}${hash}".format(
        **SCRYPT, salt=base64.b64encode(salt).decode(), hash=base64.b64encode(digest).decode())


def check_password(password: str, stored: str) -> bool:
    try:
        kind, *parts = (stored or "").split("$")
        if kind == "scrypt":
            n, r, p, salt, digest = parts
            got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                 dklen=32)
            return hmac.compare_digest(got, base64.b64decode(digest))
        if kind == "pbkdf2":                    # accounts from the first web app: pbkdf2$<salt hex>:<hash hex>
            salt, digest = parts[0].split(":")
            got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 300_000)
            return hmac.compare_digest(got.hex(), digest)
    except (ValueError, TypeError):
        return False
    return False


def password_problem(password: str, email: str = "") -> str:
    if len(password) < 10:
        return "Use at least 10 characters."
    if email and password.lower() == email.lower():
        return "The password must not be your email address."
    if len(set(password)) < 5:
        return "Use more different characters."
    return ""


# --------------------------------------------------------------------------- signed tokens
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign(data: dict, purpose: str, ttl: int) -> str:
    body = _b64(json.dumps({**data, "_p": purpose, "_e": int(time.time()) + ttl}, separators=(",", ":")).encode())
    mac = hmac.new(session_secret(), f"{purpose}.{body}".encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def unsign(token: str | None, purpose: str) -> dict | None:
    """The data, or None when the token is forged, for another purpose, or expired."""
    try:
        body, mac = (token or "").split(".")
        want = hmac.new(session_secret(), f"{purpose}.{body}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_unb64(mac), want):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if data.get("_p") != purpose or data.get("_e", 0) < time.time():
        return None
    return data


SESSION_DAYS = 14


def make_session(user_id: str, version: int) -> str:
    return sign({"u": user_id, "v": version}, "session", SESSION_DAYS * 86400)


# --------------------------------------------------------------------------- encrypted keys
class SecretBox:
    def __init__(self, key: bytes | None = None):
        from cryptography.fernet import Fernet
        if key is None:
            env = os.environ.get("MULTI_MASTER_KEY", "")
            key = env.encode() if env else _key_file("master.key", Fernet.generate_key)
        self._f = Fernet(key)

    def seal(self, value: str) -> str:
        return self._f.encrypt(value.encode()).decode()

    def open(self, value: str) -> str:
        return self._f.decrypt(value.encode()).decode()


def key_hint(key: str) -> str:
    """What the account page may show about a key: its kind and last 4 characters, never the key."""
    from ..llm import is_gemini, is_openrouter
    kind = "Gemini" if is_gemini(key) else "OpenRouter" if is_openrouter(key) else "Claude"
    return f"{kind} …{key[-4:]}" if len(key) >= 8 else kind


def new_id(prefix: str = "u") -> str:
    return prefix + secrets.token_hex(8)
