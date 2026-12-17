"""Pocket on the server (JAKO_CLOUD=1): always on, reachable from the phone and the laptop.

- Secrets: the owner's own AI key and Gmail app password come from their Job Hunter account (stored
  encrypted there); nothing is copied into files.
- Jobs: Hawkeye reads and updates the owner's job list on the server (not the laptop's old one).
- Sign-in: every page and API needs a session cookie. It is issued only through Job Hunter: the owner signs
  in there, opens /jako, and Job Hunter hands over a 2-minute signed ticket (same signing key as Job Hunter,
  so nothing to set up). Only the laptop link's own endpoints use their token instead.
"""
from __future__ import annotations

import json
import logging
from datetime import date

log = logging.getLogger("jako.cloud")

SESSION_DAYS = 30
OPEN_PATHS = ("/login", "/api/health", "/api/hands/poll", "/api/hands/result", "/api/wake", "/api/wake/stream",   # own token each
              # the app's install files: the phone fetches them without the session cookie (nothing private)
              "/manifest.webmanifest", "/sw.js", "/icon-192.png", "/icon-512.png", "/icon-maskable.png",
              "/apple-touch-icon.png")


def _engine():
    from jobhunter.multiuser.schema import database_url, make_engine
    return make_engine(database_url())


def owner_id(email: str, engine=None) -> str:
    from sqlalchemy import and_, select
    from jobhunter.multiuser.schema import users
    engine = engine or _engine()
    with engine.connect() as conn:
        return conn.execute(select(users.c.id).where(and_(users.c.email == email, users.c.role == "admin",
                                                          users.c.disabled.is_(False)))).scalar() or ""


def load_owner_secrets(cfg, engine=None) -> None:
    """AI key and Gmail of the owner, decrypted in memory only."""
    from sqlalchemy import and_, select
    from jobhunter.multiuser.schema import secrets_table, service_settings
    from jobhunter.multiuser.security import SecretBox
    try:
        engine = engine or _engine()
        uid = owner_id(cfg.owner_email, engine)
        box = SecretBox()
        with engine.connect() as conn:
            key = conn.execute(select(secrets_table.c.value).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name == "ai_key"))).scalar()
            mails = conn.execute(select(secrets_table.c.value).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name.like("mailbox%")))).scalars().all()
            mails += conn.execute(select(service_settings.c.value).where(service_settings.c.name == "mailbox")).scalars().all()
        if key and not cfg.api_key:
            cfg.api_key = box.open(key)
        for mail in mails:
            if cfg.gmail_password:
                break
            m = json.loads(box.open(mail))
            if m.get("address", "").lower() == cfg.owner_email:   # only the owner's own mailbox
                cfg.gmail_address, cfg.gmail_password = m["address"], m["password"]
        cfg.jobs_owner_id = uid
    except Exception as exc:                                     # Pocket still starts and says what is missing
        log.warning("Could not load the owner's key/Gmail from Job Hunter: %s", type(exc).__name__)


class ServerJobs:
    """The few things Hawkeye needs, on the owner's server job list (same shape as jobhunter.storage.Store)."""

    def __init__(self, user_id: str, engine=None):
        self.user_id = user_id
        self.engine = engine or _engine()

    def list(self, limit: int = 100_000, include_skipped: bool = True) -> list[dict]:
        from sqlalchemy import select
        from jobhunter.multiuser.schema import matches, postings
        m, p = matches.c, postings.c
        q = (select(m.posting_uid.label("uid"), m.score, m.status, m.applied_at, m.excluded_reason, m.ai_summary,
                    p.company, p.title, p.location, p.url, p.apply_url, p.description, p.posted_at)
             .join(postings, p.uid == m.posting_uid).where(m.user_id == self.user_id))
        if not include_skipped:
            q = q.where(m.status != "skipped")
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(q.order_by(m.score.desc()).limit(limit)).mappings()]
        for r in rows:                                   # the AI check's notes help Pocket explain a job
            if r.get("ai_summary"):
                r["description"] = f"[Fit check] {r['ai_summary']}\n\n{r.get('description') or ''}"
        return rows

    def update(self, uid: str, **values) -> None:
        from sqlalchemy import and_, update
        from jobhunter.multiuser.schema import matches
        allowed = {k: v for k, v in values.items() if k == "status"}
        if allowed:
            with self.engine.begin() as conn:
                conn.execute(update(matches).where(and_(matches.c.user_id == self.user_id,
                                                        matches.c.posting_uid == uid)).values(**allowed))

    def mark_applied(self, uid: str) -> None:
        from sqlalchemy import and_, update
        from jobhunter.multiuser.schema import matches
        with self.engine.begin() as conn:
            conn.execute(update(matches).where(and_(matches.c.user_id == self.user_id, matches.c.posting_uid == uid))
                         .values(status="applied", applied_at=date.today().isoformat()))

    def autoapply(self, action: str) -> str:
        """Pocket's automatic applying on the server: start (switch on + run now), stop, or status."""
        import time
        from sqlalchemy import select, update
        from jobhunter.multiuser import queue
        from jobhunter.multiuser.autoapply import RUN_HOURS, counts_today
        from jobhunter.multiuser.schema import tasks, users
        action = (action or "status").strip().lower()
        with self.engine.begin() as conn:
            on = bool(conn.execute(select(users.c.autoapply).where(users.c.id == self.user_id)).scalar())
            busy = conn.execute(select(tasks.c.status).where(tasks.c.user_id == self.user_id, tasks.c.kind == "autoapply",
                                                              tasks.c.status.in_(("queued", "running")))).first()
            if action in ("start", "on", "run"):
                conn.execute(update(users).where(users.c.id == self.user_id).values(autoapply=True))
                started = busy is not None or queue.enqueue(
                    conn, "autoapply", {}, self.user_id, priority=2, max_attempts=1,
                    dedupe_key=f"autoapply:{self.user_id}:now:{int(time.time() // 600)}") is not None
                hours = ", ".join(f"{h}:00" for h in RUN_HOURS)
                return ("Automatic applying is ON. " + ("A run is already going." if busy else
                        "A run starts now (a few minutes)." if started else "A run started a few minutes ago.") +
                        f" After this it runs by itself at {hours}. Reports come as notifications and on the "
                        "'Applied by Pocket' page.")
            if action in ("stop", "off", "pause"):
                conn.execute(update(users).where(users.c.id == self.user_id).values(autoapply=False))
                return "Automatic applying is OFF." + (" The run that is going now finishes its current job." if busy else "")
        n = counts_today(self.engine, self.user_id)
        sent = n.get("applied", 0)
        need = sum(v for k, v in n.items() if k.startswith("needs"))
        return (f"Automatic applying is {'ON' if on else 'OFF'}{' (a run is going now)' if busy else ''}. "
                f"Today: {sent} sent, {need} need you, {sum(n.values()) - sent - need} skipped or other.")

    def form_questions(self) -> str:
        from jobhunter.multiuser import formanswers
        from jobhunter.multiuser.files import make_files
        return formanswers.listing(make_files(), self.user_id)

    def answer_form_question(self, question: str, answer: str, forget: bool = False) -> str:
        """Saved by Job Hunter's own worker (it owns the files): ready within a minute."""
        from jobhunter.multiuser import formanswers, queue
        from jobhunter.multiuser.files import make_files
        question, answer = (question or "").strip(), (answer or "").strip()
        if not question or (not answer and not forget):
            return "I need the question and the answer."
        known = formanswers.load(make_files(), self.user_id)
        k = formanswers.find(known, question)
        shown = known[k]["question"] if k else question
        with self.engine.begin() as conn:
            queue.enqueue(conn, "formanswer", {"question": shown, "answer": answer, "forget": bool(forget)},
                          self.user_id, priority=1, max_attempts=3)
        if forget:
            return f"Removing the saved answer to: {shown}."
        return (f"Saved for every form: {shown} → {answer}." + ("" if k else " (a new question)") +
                " Jobs that waited for it are tried again in the next run.")


# ------------------------------------------------------------------ sign-in
def session_cookie(user_id: str) -> str:
    from jobhunter.multiuser.security import sign
    return sign({"u": user_id}, "jako-session", SESSION_DAYS * 86400)


def ticket_ok(ticket: str, cfg) -> str:
    """The owner's id when Job Hunter's 2-minute ticket is genuine and is for the owner, else ''."""
    from jobhunter.multiuser.security import unsign
    data = unsign(ticket, "jako-ticket") or {}
    want = getattr(cfg, "jobs_owner_id", "") or owner_id(cfg.owner_email)
    return want if want and data.get("u") == want else ""


def session_ok(cookie: str | None, cfg) -> bool:
    from jobhunter.multiuser.security import unsign
    data = unsign(cookie, "jako-session") or {}
    want = getattr(cfg, "jobs_owner_id", "") or owner_id(cfg.owner_email)
    return bool(want) and data.get("u") == want


def protect(app, cfg) -> None:
    """Every page needs the owner's session, except the laptop link (its own token) and the sign-in itself."""
    from fastapi import Request
    from fastapi.responses import JSONResponse, RedirectResponse

    @app.middleware("http")
    async def owner_only(request: Request, call_next):
        path = request.url.path
        if path in OPEN_PATHS or session_ok(request.cookies.get("jako_s"), cfg):
            resp = await call_next(request)
            resp.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "same-origin"})
            return resp
        if path.startswith("/api/"):
            return JSONResponse({"error": "sign in"}, status_code=401)
        return RedirectResponse(f"{cfg.jobhunter_url}/jako", status_code=303)

    @app.get("/login")
    def login(t: str = ""):
        uid = ticket_ok(t, cfg)
        if not uid:
            return RedirectResponse(f"{cfg.jobhunter_url}/jako", status_code=303)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie("jako_s", session_cookie(uid), max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=True, samesite="lax")
        return resp
