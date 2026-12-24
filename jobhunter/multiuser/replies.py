"""Replies to Pocket's owner's applications, read from his own Gmail (read-only, the same app password Job Hunter
already uses for job alerts):

    interview / assessment invitation  -> the job becomes 'interview'  + a notification ("Interview invite!")
    rejection                          -> the job becomes 'rejected'   + a notification

Only emails that clearly belong to ONE company you applied to are used (the laptop version's rules in
jobhunter.inbox). Nothing in the mailbox is changed and nothing is sent. Emails already read are remembered
(sealed, in user_secrets 'replies_seen').
"""
from __future__ import annotations

import json
import logging
import re
import tempfile
from pathlib import Path

from sqlalchemy import and_, select, update

from .schema import matches, now, postings, secrets_table

log = logging.getLogger("jobhunter")
SEEN = "replies_seen"
DAYS_BACK = 14


class ServerStore:
    """The few things jobhunter.inbox.check_replies needs, on one user's server job list."""

    def __init__(self, engine, user_id: str):
        self.engine, self.user_id, self.changed = engine, user_id, []

    def list(self, limit: int = 100_000, **_) -> list[dict]:
        m, p = matches.c, postings.c
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(
                select(m.posting_uid.label("uid"), m.status, m.notes, m.applied_at, p.company, p.title, p.location)
                .join(postings, p.uid == m.posting_uid)
                .where(and_(m.user_id == self.user_id, m.status.in_(("applied", "interview", "rejected", "offer"))))
                .limit(limit)).mappings()]

    def update(self, uid: str, **values) -> None:
        allowed = {k: v for k, v in values.items() if k in ("status", "notes")}
        if not allowed:
            return
        with self.engine.begin() as conn:
            conn.execute(update(matches).where(and_(matches.c.user_id == self.user_id, matches.c.posting_uid == uid))
                         .values(**allowed))
        if allowed.get("status"):
            self.changed.append((uid, allowed["status"]))
        elif "possible invitation" in (allowed.get("notes") or "").rsplit("\n", 1)[-1]:
            self.changed.append((uid, "maybe"))


def _seen_load(engine, box, user_id: str) -> bytes:
    with engine.connect() as conn:
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == SEEN))).scalar()
    try:
        return box.open(sealed).encode() if sealed else b""
    except Exception:
        return b""


def _seen_save(engine, box, user_id: str, data: bytes) -> None:
    from sqlalchemy import delete, insert
    with engine.begin() as conn:
        conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id, secrets_table.c.name == SEEN)))
        conn.execute(insert(secrets_table).values(user_id=user_id, name=SEEN, value=box.seal(data.decode()), hint=""))


def _old(notes: str, days: int = 3) -> bool:
    """Is the email behind the newest note older than `days`? ('[2026-12-14] rejection: ...')"""
    import datetime as dt
    found = re.findall(r"^\[(\d{4}-\d{2}-\d{2})\] (?!status:)", notes, re.M)
    return bool(found) and dt.date.fromisoformat(found[-1]) < dt.date.today() - dt.timedelta(days=days)


def check(engine, box, user_id: str, address: str, password: str, cfg: dict, checker=None, tell=None) -> list[str]:
    """Read recent emails of one mailbox; update interview / rejected jobs and notify. Returns the changes."""
    from .. import inbox
    checker = checker or inbox.check_replies
    store = ServerStore(engine, user_id)
    with tempfile.TemporaryDirectory() as tmp:
        seen = Path(tmp) / "seen.json"
        old = _seen_load(engine, box, user_id)
        if old:
            seen.write_bytes(old)
        # not cfg["days_back"]: that is the job-alert reader's setting (2 days); answers not booked in time were lost
        changes = checker(store, address, password, {**cfg, "days_back": DAYS_BACK},
                          seen, skip_senders=list(cfg.get("senders") or []))
        if seen.exists():
            _seen_save(engine, box, user_id, seen.read_bytes())
    if store.changed:
        if tell is None:
            from .autoapply import notify
            tell = lambda text: notify(engine, box, user_id, text)   # noqa: E731
        jobs = {j["uid"]: j for j in store.list()}
        for uid, status in store.changed:
            j = jobs.get(uid) or {}
            if status != "interview" and _old(j.get("notes") or ""):      # read again after a rule change: corrected,
                continue                                                  # without old news; an invitation is always told
            name = f"{j.get('title', '')} – {j.get('company', '')}".strip(" –")
            if status == "interview" and "ASSESSMENT to do" in (j.get("notes") or "").rsplit("\n", 1)[-1]:
                tell(f"📝 Online test to do: {name}. Check your Gmail for the link and the deadline.")
            elif status == "interview":
                tell(f"🎉 Interview invite: {name}. Job Hunter now shows it as 'interview'. Check your Gmail to reply.")
            elif status == "maybe" and j.get("status") == "applied":      # in contact already: you know about it
                tell(f"📬 Possible invitation: {name}. The email is not clear, so the status did not change. "
                     "Please check your Gmail.")
            elif status == "rejected":
                tell(f"Rejection from {j.get('company', 'a company')} ({j.get('title', '')}). Marked in Job Hunter. "
                     "Onwards - Pocket keeps applying.")
    for line in changes:
        log.info("Reply for %s: %s", user_id, line)
    return changes
