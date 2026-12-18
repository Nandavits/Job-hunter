"""The task queue, kept in PostgreSQL (no extra Redis/RabbitMQ to run for 100 users).

Any number of workers take tasks at the same time without taking the same one twice:
    SELECT ... FOR UPDATE SKIP LOCKED
A task that fails is retried later (1, 4, 9 ... minutes), up to max_attempts, then marked failed for an admin.
A worker that dies mid-task leaves its task 'running'; after STALE seconds another worker takes it over.
`dedupe_key` makes enqueueing idempotent: "collect at 10:30" exists once, however many workers ask.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import and_, delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from .schema import now, tasks

log = logging.getLogger("jobhunter")
STALE = 5 * 60           # running workers stamp their task every 30 s; 5 min without = the worker stopped
STALE_COLLECT = STALE


def enqueue(conn, kind: str, payload: dict | None = None, user_id: str | None = None, *, priority: int = 5,
            dedupe_key: str | None = None, delay: float = 0, max_attempts: int = 4) -> int | None:
    """Add a task (inside the caller's transaction). Returns its id, or None if it was already queued."""
    values = dict(kind=kind, user_id=user_id, payload=json.dumps(payload or {}), status="queued",
                  priority=priority, attempts=0, max_attempts=max_attempts, run_after=now() + delay,
                  dedupe_key=dedupe_key, created_at=now(), error="")
    if dedupe_key:
        if conn.execute(select(tasks.c.id).where(tasks.c.dedupe_key == dedupe_key)).first():
            return None
        nested = conn.begin_nested()                          # two workers racing: the second insert loses
        try:
            new_id = conn.execute(insert(tasks).values(**values)).inserted_primary_key[0]
            nested.commit()
            return new_id
        except IntegrityError:
            nested.rollback()
            return None
    return conn.execute(insert(tasks).values(**values)).inserted_primary_key[0]


OWN_LANE = ("autoapply", "adcheck", "adread")                              # only a worker started for it (it has a browser)


def claim(engine: Engine, worker: str, kinds: list[str] | None = None) -> dict | None:
    """Take the next ready task for this worker, or None."""
    t = tasks.c
    ready = and_(t.status == "queued", t.run_after <= now())
    if kinds:
        ready = and_(ready, t.kind.in_(kinds))
    else:                                              # a general worker: never the lanes that need their own tools
        ready = and_(ready, t.kind.notin_(OWN_LANE))
    with engine.begin() as conn:
        pick = select(t.id).where(ready).order_by(t.priority, t.id).limit(1)
        if conn.dialect.name == "postgresql":
            pick = pick.with_for_update(skip_locked=True)
        row = conn.execute(pick).first()
        if not row:
            return None
        claimed = conn.execute(
            update(tasks).where(and_(t.id == row.id, t.status == "queued"))       # still free (SQLite)
            .values(status="running", locked_by=worker, locked_at=now(), started_at=now(), attempts=t.attempts + 1))
        if claimed.rowcount != 1:
            return None
        task = dict(conn.execute(select(tasks).where(t.id == row.id)).mappings().one())
    task["payload"] = json.loads(task["payload"] or "{}")
    return task


def done(engine: Engine, task_id: int, note: str = "") -> None:
    with engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == task_id)
                     .values(status="done", finished_at=now(), error=note[:2000]))   # locked_by stays: who did it


def fail(engine: Engine, task: dict, error: str) -> str:
    """Retry later with growing pauses, or give up. Returns the new status."""
    retry = task["attempts"] < task["max_attempts"]
    with engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == task["id"]).values(
            status="queued" if retry else "failed", locked_by=None, error=error[:2000],
            run_after=now() + 60 * task["attempts"] ** 2, finished_at=None if retry else now()))
    log.warning("Task %s %s (attempt %d) failed: %s%s", task["id"], task["kind"], task["attempts"], error[:200],
                "; will retry" if retry else "; gave up")
    return "queued" if retry else "failed"


def requeue_stale(engine: Engine) -> int:
    """Tasks of workers that died (laptop slept, container killed) go back into the queue."""
    t = tasks.c
    n = 0
    with engine.begin() as conn:
        for kind_is_collect, limit in ((True, STALE_COLLECT), (False, STALE)):
            kind = t.kind == "collect" if kind_is_collect else t.kind != "collect"
            result = conn.execute(update(tasks).where(and_(t.status == "running", kind, t.locked_at < now() - limit))
                                  .values(status="queued", locked_by=None, error="worker stopped; retried"))
            n += result.rowcount or 0
    return n


def retry(engine: Engine, task_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(update(tasks).where(and_(tasks.c.id == task_id, tasks.c.status == "failed"))
                     .values(status="queued", attempts=0, run_after=now(), error=""))


def retry_failed_if_asked(engine: Engine) -> int:
    """The admin pressed 'Retry failed tasks': queue every failed task again (worker side, owner login)."""
    from .schema import service_settings
    with engine.begin() as conn:
        asked = conn.execute(delete(service_settings).where(service_settings.c.name == "retry-failed")).rowcount
    if not asked:
        return 0
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(select(tasks.c.id).where(tasks.c.status == "failed"))]
    for task_id in ids:
        retry(engine, task_id)
    return len(ids)


def history(engine: Engine, n: int = 8) -> list[dict]:
    """The last job searches and every running task, for the admin page (no user data)."""
    cols = "id, kind, status, attempts, locked_at, finished_at, error"
    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            rows = conn.execute(text(f"SELECT {cols} FROM search_history ORDER BY id DESC LIMIT :n"), {"n": n + 10})
        else:
            t = tasks.c
            rows = conn.execute(select(t.id, t.kind, t.status, t.attempts,
                                       func.coalesce(t.started_at, t.locked_at).label("locked_at"), t.finished_at, t.error)
                                .where((t.kind == "collect") | (t.status == "running")).order_by(t.id.desc()).limit(n + 10))
        out = [dict(r._mapping) for r in rows]
    running = [r for r in out if r["status"] == "running"]
    searches = [r for r in out if r["kind"] == "collect" and r["status"] != "running"][:n]
    return running + searches


def counts(engine: Engine) -> dict:
    """{kind: {status: n}} for the admin page (no user data)."""
    out: dict[str, dict[str, int]] = {}
    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            rows = conn.execute(text("SELECT kind, status, n FROM queue_health"))
        else:
            rows = conn.execute(select(tasks.c.kind, tasks.c.status, func.count()).group_by(tasks.c.kind, tasks.c.status))
        for kind, status, n in rows:
            out.setdefault(kind, {})[status] = int(n)
    return out


def failures(engine: Engine, day: float = 86400.0) -> dict:
    """{kind: {"last": error line, "at": when, "recent": failed in the last 24 hours}} for the admin page.
    On PostgreSQL through a view without user data (the web app cannot read other people's tasks)."""
    out: dict[str, dict] = {}
    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            rows = conn.execute(text("SELECT kind, finished_at, error FROM task_failures ORDER BY id DESC LIMIT 2000"))
        else:
            rows = conn.execute(select(tasks.c.kind, tasks.c.finished_at, tasks.c.error)
                                .where(tasks.c.status == "failed").order_by(tasks.c.id.desc()).limit(2000))
        for kind, at, error in rows:
            line = ((error or "").strip().splitlines() or [""])[-1][:160]
            row = out.setdefault(kind, {"last": line, "at": at, "recent": 0})
            if at and now() - at < day:
                row["recent"] += 1
    return out


def purge_done(engine: Engine, older_than_days: int = 7) -> int:
    with engine.begin() as conn:
        result = conn.execute(tasks.delete().where(and_(tasks.c.status == "done",
                                                        tasks.c.finished_at < now() - older_than_days * 86400)))
    return result.rowcount or 0
