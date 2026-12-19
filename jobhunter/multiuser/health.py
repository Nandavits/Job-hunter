"""Health checks with email warnings to the admins: problems are reported the same day, not noticed weeks later.

Run by the main worker every 15 minutes. Each problem is emailed once, again after 12 hours if it is still
there, and an "all good again" email follows when it is gone. Failed tasks count as a problem only while they
are still happening (none for six hours = over). Only counts and times are sent, no user data.
"""
from __future__ import annotations

import json
import logging
import os

from sqlalchemy import and_, delete, func, insert, select

from .schema import matches, now, postings, service_settings, tasks, users

log = logging.getLogger("jobhunter")

EVERY = 15 * 60                     # how often the checks run
REPEAT = 12 * 3600                  # a problem still there is emailed again after this
NO_SEARCH = int(os.environ.get("MULTI_ALERT_NO_SEARCH", str(2 * 3600)))   # no finished search for this long
FAILED_LIMIT = 3                    # failed tasks in the last 24 hours
QUIET = 6 * 3600                    # no failure for this long: the failures are over (fixed), stop warning


def problems(engine) -> dict[str, str]:
    """{key: what is wrong} for everything that looks wrong right now."""
    out: dict[str, str] = {}
    t = tasks.c
    with engine.connect() as conn:
        last_done = conn.execute(select(func.max(t.finished_at)).where(and_(t.kind == "collect", t.status == "done"))).scalar()
        first_task = conn.execute(select(func.min(t.created_at))).scalar()
        running = conn.execute(select(func.min(func.coalesce(t.started_at, t.locked_at))).where(and_(
            t.kind == "collect", t.status == "running"))).scalar()
        failed = conn.execute(select(t.kind, func.count(), func.max(t.error), func.max(t.finished_at)).where(and_(
            t.status == "failed", t.finished_at > now() - 86400)).group_by(t.kind)).all()
        orphans = conn.execute(select(func.count()).select_from(
            matches.outerjoin(postings, postings.c.uid == matches.c.posting_uid)).where(postings.c.uid.is_(None))).scalar()
        stuck_cv = conn.execute(select(func.count()).where(and_(
            t.kind == "tailor", t.status == "queued", t.run_after < now() - 3 * 3600))).scalar()
    since = last_done or first_task
    if since and now() - since > NO_SEARCH:
        hours = (now() - since) / 3600
        out["no-search"] = (f"No job search has finished for {hours:.1f} hours (normally every ~30 minutes)."
                            + (f" One has been running for {int((now() - running) // 60)} minutes." if running else
                               " None is running."))
    n_failed = sum(n for _, n, _, _ in failed)
    newest = max((at or 0 for _, _, _, at in failed), default=0)
    # Only while failures are still happening. Counting every failure of the last day kept the warning (and its
    # 12-hourly repeat) coming for a day after the cause was fixed.
    if n_failed >= FAILED_LIMIT and now() - newest < QUIET:
        detail = "; ".join(f"{k}: {n} (last error: {(e or '')[:150]})" for k, n, e, _ in failed)
        mins = int((now() - newest) // 60)
        ago = f"{mins} minutes ago" if mins < 120 else f"{mins // 60} hours ago"
        out["failed"] = f"{n_failed} background tasks failed in the last 24 hours (newest {ago}). {detail}"
    if orphans:
        out["orphans"] = f"{orphans} list entries point to a job ad that does not exist (they cannot be shown)."
    if stuck_cv:
        out["cv-queue"] = f"{stuck_cv} CVs have been waiting for more than 3 hours."
    return out


def _state(conn) -> dict:
    raw = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "health")).scalar()
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def check(engine, send) -> list[str]:
    """Run the checks and email the admins (send(to, subject, body)). Returns the subjects sent."""
    found = problems(engine)
    with engine.begin() as conn:
        state = _state(conn)                              # {key: last time it was emailed}
        admins = [r[0] for r in conn.execute(select(users.c.email).where(and_(
            users.c.role == "admin", users.c.disabled.is_(False))))]
    sent = []
    new = {k: v for k, v in found.items() if now() - state.get(k, 0) > REPEAT}
    gone = [k for k in state if k not in found]
    from .auth import public_url
    url = public_url().rstrip("/")
    if new:
        subject = "Job Hunter: " + ("something needs a look" if len(new) > 1 else next(iter(new.values()))[:70])
        body = ("Hello,\n\nthe Job Hunter server found a problem:\n\n" + "\n\n".join(f"- {v}" for v in new.values())
                + f"\n\nDetails: {url}/admin (Last job searches)\n\nYou get this email again in 12 hours if it is "
                  "still there, and an all-clear when it is fixed.\n")
        for a in admins:
            if send(a, subject, body):
                sent.append(subject)
        for k in new:
            state[k] = now()
    if gone:
        for k in gone:
            state.pop(k, None)
        if not found:
            subject = "Job Hunter: all good again"
            for a in admins:
                if send(a, subject, "Hello,\n\nthe problem reported earlier is gone. Everything runs normally.\n"):
                    sent.append(subject)
    with engine.begin() as conn:
        conn.execute(delete(service_settings).where(service_settings.c.name == "health"))
        conn.execute(insert(service_settings).values(name="health", value=json.dumps(state), updated_at=now()))
    if found:
        log.warning("Health: %s", "; ".join(found.values()))
    return sent


def mail_sender(engine, box):
    """send(to, subject, body) using the mailbox set on the admin page."""
    from . import auth

    def send(to: str, subject: str, body: str) -> bool:
        with engine.connect() as conn:
            sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "mailbox")).scalar()
        if not sealed:
            log.warning("Health warning not emailed: no sending mailbox set on the admin page")
            return False
        try:
            data = json.loads(box.open(sealed))
            return bool(auth.send_mail(to, subject, body, data["address"], data["password"]))
        except Exception as exc:
            log.warning("Health warning not emailed: %s", exc)
            return False
    return send

