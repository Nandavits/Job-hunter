"""Logins Pocket may use when a careers site or LinkedIn asks for a sign-in (asked once per site, kept encrypted).

The person types the email/username and password on Job Hunter's "Logins for Pocket" page (HTTPS); they are sealed
with the server's key (like the AI key) and never shown again. Pocket opens them only inside the apply worker to sign
in on that site. A verification code, a CAPTCHA or "new device" check still goes to the person.
"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlparse

from sqlalchemy import and_, delete, insert, select

from .schema import apply_log, now, secrets_table

PREFIX = "login:"
NEEDS = "needs your login for "


def site_of(url: str) -> str:
    """The site a login belongs to: the host without 'www.' (a Workday tenant keeps its own host)."""
    host = (urlparse(url if "://" in (url or "") else f"https://{url}").hostname or "").lower()
    host = re.sub(r"^(www|m|de|en)\.", "", host)
    if host.endswith("linkedin.com"):
        return "linkedin.com"
    return host


def _name(site: str) -> str:
    return PREFIX + hashlib.sha256(site.encode()).hexdigest()[:20]


def save(engine, box, user_id: str, site: str, username: str, password: str) -> None:
    site = site_of(site)
    if not site or not username.strip() or not password:
        raise ValueError("Site, email/username and password are all needed.")
    value = box.seal(json.dumps({"site": site, "username": username.strip(), "password": password}))
    with engine.begin() as conn:
        conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id,
                                                      secrets_table.c.name == _name(site))))
        conn.execute(insert(secrets_table).values(user_id=user_id, name=_name(site), value=value,
                                                  hint=site[:32], updated_at=now()))


def get(engine, box, user_id: str, site: str) -> dict | None:
    with engine.connect() as conn:
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == _name(site_of(site))))).scalar()
    if not sealed:
        return None
    try:
        return json.loads(box.open(sealed))
    except Exception:
        return None


def remove(engine, user_id: str, site: str) -> None:
    with engine.begin() as conn:
        conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id,
                                                      secrets_table.c.name == _name(site_of(site)))))


def saved(conn, box, user_id: str) -> list[dict]:
    """[{site, username (masked)}] without passwords."""
    out = []
    for (value,) in conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name.like(PREFIX + "%")))):
        try:
            data = json.loads(box.open(value))
        except Exception:
            continue
        user = data.get("username", "")
        masked = (user[:2] + "…" + user[user.find("@"):]) if "@" in user else (user[:2] + "…")
        out.append({"site": data.get("site", ""), "username": masked})
    return sorted(out, key=lambda d: d["site"])


def needed(conn, user_id: str, have: set[str]) -> list[dict]:
    """Sites Pocket was stopped at for want of a login (newest first), without the ones saved since."""
    rows = conn.execute(select(apply_log.c.detail, apply_log.c.at).where(and_(
        apply_log.c.user_id == user_id, apply_log.c.detail.like(NEEDS + "%"))).order_by(apply_log.c.at.desc())).all()
    out, seen = [], set()
    for detail, at in rows:
        site = detail[len(NEEDS):].split(" ")[0].strip()
        if site and site not in seen and site not in have:
            seen.add(site)
            out.append({"site": site, "at": at, "jobs": sum(1 for d, _ in rows if d.startswith(NEEDS + site))})
    return out
