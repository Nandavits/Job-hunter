"""Push notifications to the Sahaya app on the phone / laptop (Web Push, free, no WhatsApp or Telegram needed).

The app (an installable web page) asks the browser for permission and registers a "subscription": an address at
the browser maker's push service (Google, Apple, Mozilla). We keep it sealed with the person's other secrets and
send short messages to it, signed with this server's own VAPID key (made once, kept sealed). Nothing to pay.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging

from sqlalchemy import and_, delete, insert, select

from .schema import now, secrets_table, service_settings

log = logging.getLogger("jobhunter")
PREFIX = "push:"


def contact() -> str:
    """Who runs this push sender (the push services want a link or mail address)."""
    import os
    url = os.environ.get("MULTI_PUBLIC_URL", "").strip()
    return url if url.startswith("https://") else "mailto:jobhunter@example.com"


def vapid_keys(engine, box) -> tuple[str, str]:
    """(private key PEM, public key for the browser, base64url). Made once and kept sealed."""
    with engine.connect() as conn:
        sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "vapid")).scalar()
    if not sealed:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        data = {"private": pem, "public": base64.urlsafe_b64encode(raw).decode().rstrip("=")}
        with engine.begin() as conn:                       # two processes at once: the first one wins
            if not conn.execute(select(service_settings.c.name).where(service_settings.c.name == "vapid")).first():
                conn.execute(insert(service_settings).values(name="vapid", value=box.seal(json.dumps(data)),
                                                             hint="", updated_at=now()))
        with engine.connect() as conn:
            sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "vapid")).scalar()
    data = json.loads(box.open(sealed))
    return data["private"], data["public"]


def _name(endpoint: str) -> str:
    return PREFIX + hashlib.sha256(endpoint.encode()).hexdigest()[:24]


def subscribe(engine, box, user_id: str, subscription: dict, device: str = "") -> None:
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("not a push subscription")
    value = box.seal(json.dumps({"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}}))
    with engine.begin() as conn:
        conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id,
                                                      secrets_table.c.name == _name(endpoint))))
        conn.execute(insert(secrets_table).values(user_id=user_id, name=_name(endpoint), value=value,
                                                  hint=(device or "device")[:32], updated_at=now()))


def devices(engine, user_id: str) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(secrets_table.c.name).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name.like(PREFIX + "%")))).all())


def send(engine, box, user_id: str, title: str, body: str, url: str = "/", webpush=None) -> int:
    """A notification on every device the person allowed. Returns how many got it; gone devices are forgotten."""
    with engine.connect() as conn:
        rows = conn.execute(select(secrets_table.c.name, secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name.like(PREFIX + "%")))).all()
    if not rows:
        return 0
    if webpush is None:
        try:
            from pywebpush import webpush
        except ImportError:
            log.warning("Push not sent: pywebpush is not installed")
            return 0
    private, _ = vapid_keys(engine, box)
    try:
        from py_vapid import Vapid01
        signer = Vapid01.from_pem(private.encode())
    except ImportError:
        signer = private
    payload = json.dumps({"title": title[:80], "body": body[:300], "url": url})
    sent = 0
    for name, sealed in rows:
        try:
            sub = json.loads(box.open(sealed))
            webpush(subscription_info=sub, data=payload, vapid_private_key=signer,
                    vapid_claims={"sub": contact()}, ttl=24 * 3600)
            sent += 1
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 0)
            if status in (404, 410):                       # unsubscribed / app removed: forget this device
                with engine.begin() as conn:
                    conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id,
                                                                  secrets_table.c.name == name)))
            else:
                log.warning("Push to a device failed: %s", str(exc)[:160])
    return sent
