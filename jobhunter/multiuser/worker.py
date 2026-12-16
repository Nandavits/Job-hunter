"""Background workers: run as many copies as needed (docker compose: worker replicas: 3).

Every worker also keeps the schedule: each loop it queues "collect for this 30-minute slot". The dedupe key
makes sure only ONE collect per slot exists, however many workers try, so no separate scheduler is needed.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import time
import traceback

from . import health, queue
from .collect import SLOT, run_collect, run_match
from .tailoring import queue_auto_cvs
from .fitcheck import run_fitcheck, save_ad_text
from .importer import run_import
from .expiry import close_reported
from .files import make_files
from .schema import make_engine, database_url, migrate, now
from .security import SecretBox
from .tailoring import OverBudget, run_tailor

log = logging.getLogger("jobhunter")

# The longest a task may run. A task still going after this is stuck (a site or mailbox that never answers):
# the worker gives it back to the queue and restarts itself (docker starts it again within seconds).
LIMITS = {"collect": int(os.environ.get("MULTI_COLLECT_LIMIT", str(150 * 60))), "tailor": 15 * 60,
          "autoapply": 100 * 60, "adread": 40 * 60, "adcheck": 30 * 60}  # a search takes ~90 min
DEFAULT_LIMIT = 20 * 60


def schedule_due(engine) -> bool:
    from sqlalchemy import and_, select
    from .schema import tasks
    slot = int(now() // SLOT)
    with engine.begin() as conn:
        busy = conn.execute(select(tasks.c.id).where(and_(tasks.c.kind == "collect",
                                                          tasks.c.status.in_(["queued", "running"])))).first()
        if busy:                                   # the last search is still going: never two at once
            return False
        return queue.enqueue(conn, "collect", {"slot": slot}, None, priority=1, dedupe_key=f"collect:{slot}",
                             max_attempts=2) is not None


def search_note(result) -> str:
    """'germany 12 min · india 9 min · emails 1 min · 34 new' for the admin page."""
    if not isinstance(result, dict):
        return ""
    parts = [f"{k} {max(1, round(v / 60)) if v >= 30 else '<1'} min" for k, v in (result.get("took") or {}).items()]
    merged = f" · {result['merged']} duplicates merged" if result.get("merged") else ""
    merged += f" · {result['texts_read']} full ads read" if result.get("texts_read") else ""
    return " · ".join(parts + [f"{result.get('new', 0)} new jobs"]) + merged


class Worker:
    def __init__(self, engine=None, files=None, box=None, name: str | None = None, kinds=None, handlers=None):
        self.engine = engine or make_engine(database_url())
        self.files = files or make_files()
        self.box = box or SecretBox()
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        env_kinds = [k.strip() for k in os.environ.get("MULTI_WORKER_KINDS", "").split(",") if k.strip()]
        self.kinds = kinds or env_kinds or None       # e.g. "tailor": a fast lane only for CVs + letters
        self.stopping = False
        self.current: tuple[dict, float] | None = None    # the task being done and when it started
        self.handlers = {
            "collect": lambda t: run_collect(self.engine, box=self.box, check_expiry=True),
            "match": lambda t: {**run_match(self.engine, t["user_id"]), "cvs_queued": queue_auto_cvs(self.engine, t["user_id"]),
                                "ads": self.queue_adcheck(t["user_id"])},
            "fitcheck": lambda t: run_fitcheck(self.engine, self.box, t["user_id"]),
            "autoapply": lambda t: self.run_autoapply(t["user_id"], test=bool(t["payload"].get("test"))),
            "adtext": lambda t: save_ad_text(self.engine, self.box, t["user_id"], t["payload"]["posting"],
                                             t["payload"]["text"]),
            "close": lambda t: close_reported(self.engine, t["payload"]["posting"]),
            "formanswer": lambda t: self.save_form_answer(t["user_id"], t["payload"]),
            "adcheck": lambda t: self.check_ads(t["user_id"]),
            "adread": lambda t: self.read_ads(t["user_id"]),
            "import": lambda t: run_import(self.engine, t["user_id"], t["payload"]["rows"]),
            "tailor": lambda t: run_tailor(self.engine, self.files, self.box, t["user_id"], t["payload"]["posting"], auto=bool(t["payload"].get("auto"))),
            **(handlers or {}),
        }

    def queue_adcheck(self, user_id: str) -> bool:
        """After scoring: read and check the new open jobs (Pocket's owner only: it uses the AI key)."""
        from sqlalchemy import select
        from .schema import users
        with self.engine.begin() as conn:
            role = conn.execute(select(users.c.role).where(users.c.id == user_id)).scalar()
            if role != "admin":
                return False
            return queue.enqueue(conn, "adcheck", {}, user_id, priority=3,
                                 dedupe_key=f"adcheck:{user_id}:{int(time.time() // 900)}") is not None

    def check_ads(self, user_id: str) -> dict:
        from .adcheck import check_open
        result = check_open(self.engine, self.box, user_id)
        with self.engine.begin() as conn:
            if result.get("more"):                               # a big backlog: the next batch right away
                queue.enqueue(conn, "adcheck", {}, user_id, priority=3,
                              dedupe_key=f"adcheck:{user_id}:more:{int(time.time())}")
            elif result.get("for_pocket"):                       # what plain reading could not: Pocket's browser
                queue.enqueue(conn, "adread", {}, user_id, priority=3,
                              dedupe_key=f"adread:{user_id}:{int(time.time() // 900)}")
        return result

    def read_ads(self, user_id: str) -> dict:
        from .adcheck import read_with_browser
        result = read_with_browser(self.engine, self.box, user_id)
        if result.get("more"):
            with self.engine.begin() as conn:
                queue.enqueue(conn, "adread", {}, user_id, priority=3,
                              dedupe_key=f"adread:{user_id}:more:{int(time.time())}")
        return result

    def save_form_answer(self, user_id: str, payload: dict) -> dict:
        """Pocket's chat saves an answer through the queue (this worker owns the files)."""
        from . import formanswers
        if payload.get("forget"):
            return {"note": formanswers.forget(self.files, user_id, str(payload.get("question") or ""))}
        return {"note": formanswers.answer(self.files, user_id, str(payload.get("question") or ""),
                                           str(payload.get("answer") or ""))}

    def run_one(self) -> bool:
        """Do one task if there is one. Returns whether a task was done."""
        task = queue.claim(self.engine, self.name, self.kinds)
        if not task:
            return False
        started = time.monotonic()
        self.current = (task, started)
        try:
            result = self.handlers[task["kind"]](task)
            queue.done(self.engine, task["id"], search_note(result) if task["kind"] == "collect" else "")
            log.info("Task %s %s done in %.1fs: %s", task["id"], task["kind"], time.monotonic() - started, result)
        except OverBudget as exc:                      # not an error: try again in 6 hours, attempts not used
            with self.engine.begin() as conn:
                from sqlalchemy import update
                from .schema import tasks
                conn.execute(update(tasks).where(tasks.c.id == task["id"]).values(
                    status="queued", attempts=task["attempts"] - 1, run_after=now() + 6 * 3600, error=str(exc),
                    locked_by=None))
        except Exception as exc:
            log.debug(traceback.format_exc())
            queue.fail(self.engine, task, f"{type(exc).__name__}: {exc}")
        finally:
            self.current = None
        return True

    def overdue(self) -> dict | None:
        """The current task, if it has run longer than its limit."""
        cur = self.current
        if not cur:
            return None
        task, started = cur
        return task if time.monotonic() - started > LIMITS.get(task["kind"], DEFAULT_LIMIT) else None

    def heartbeat(self) -> None:
        """'Still working on it': a task without a heartbeat for STALE seconds belonged to a stopped worker."""
        cur = self.current
        if not cur:
            return
        try:                                            # during a long task (a 25-minute search) too
            if time.monotonic() - getattr(self, "_last_alive", 0.0) > 50:
                self.say_alive()
                self._last_alive = time.monotonic()
        except Exception as exc:
            log.warning("Could not note that this worker is alive: %s", exc)
        try:
            from sqlalchemy import and_, update
            from .schema import tasks
            with self.engine.begin() as conn:
                conn.execute(update(tasks).where(and_(tasks.c.id == cur[0]["id"], tasks.c.status == "running",
                                                      tasks.c.locked_by == self.name)).values(locked_at=now()))
        except Exception as exc:
            log.warning("Heartbeat failed: %s", exc)

    def give_up_stuck(self, task: dict) -> None:
        """Put a stuck task back (or fail it after its last attempt) so the next worker starts clean."""
        mins = LIMITS.get(task["kind"], DEFAULT_LIMIT) // 60
        queue.fail(self.engine, task, f"stopped: still running after {mins} minutes (stuck)")

    def watchdog(self, check_every: float = 30.0, exit=os._exit) -> None:
        while not self.stopping:
            time.sleep(check_every)
            self.heartbeat()
            task = self.overdue()
            if task:
                log.error("Task %s %s is stuck; restarting the worker", task["id"], task["kind"])
                try:
                    self.give_up_stuck(task)
                finally:
                    exit(70)                                 # the stuck call can't be interrupted: start over

    def run_autoapply(self, user_id: str, test: bool = False) -> dict:
        from . import autoapply, health
        return autoapply.run_autoapply(self.engine, self.files, self.box, user_id, submit=not test,
                                       max_jobs=10 if test else None,
                                       mail=None if test else health.mail_sender(self.engine, self.box))

    def say_alive(self) -> None:
        """For the Admin page: which workers run, for which tasks, last seen when (no user data)."""
        import json as _json
        from sqlalchemy import delete as _delete, insert as _insert
        from .schema import now, service_settings
        lane = ",".join(self.kinds) if self.kinds else "all"
        name = ("alive:" + lane)[:32]
        with self.engine.begin() as conn:
            conn.execute(_delete(service_settings).where(service_settings.c.name == name))
            conn.execute(_insert(service_settings).values(
                name=name, hint="", updated_at=now(),
                value=_json.dumps({"worker": self.name[:60], "lane": lane, "at": now(),
                                   "busy": (self.current[0]["kind"] if self.current else "")})))

    def loop(self, idle_sleep: float = 5.0) -> None:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        log.info("Worker %s started", self.name)
        import threading
        threading.Thread(target=self.watchdog, daemon=True, name="watchdog").start()
        last_house = 0.0
        last_health = time.monotonic() - 10 * 60     # first check 5 minutes after a start (let things settle)
        checks_health = os.environ.get("MULTI_NO_SCHEDULE") != "1"   # one worker checks, not every copy
        send = None
        while not self.stopping:
            if time.monotonic() - last_house > 60:          # housekeeping once a minute
                last_house = time.monotonic()
                try:
                    self.say_alive()
                except Exception as exc:
                    log.warning("Could not note that this worker is alive: %s", exc)
                try:
                    if os.environ.get("MULTI_NO_SCHEDULE") != "1":      # load tests: no real job search
                        schedule_due(self.engine)
                        from . import autoapply
                        if autoapply.apply_due():               # 8, 13 and 18 o'clock: Pocket applies
                            autoapply.schedule_autoapply(self.engine)
                    queue.requeue_stale(self.engine)
                    if checks_health:
                        retried = queue.retry_failed_if_asked(self.engine)
                        if retried:
                            log.info("Admin asked: %d failed task(s) queued again", retried)
                    if checks_health and time.monotonic() - last_health > health.EVERY:
                        last_health = time.monotonic()
                        send = send or health.mail_sender(self.engine, self.box)
                        health.check(self.engine, send)
                    queue.purge_done(self.engine)
                except Exception as exc:
                    log.warning("Housekeeping failed: %s", exc)
            try:
                busy = self.run_one()
            except Exception as exc:                        # database away for a moment: wait, don't die
                log.warning("Worker could not reach the database: %s", exc)
                busy = False
            if not busy:
                time.sleep(idle_sleep)
        log.info("Worker %s stopped", self.name)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    engine = make_engine(database_url())
    migrate(engine)
    try:
        from .fitcheck import rekey_checks
        rekey_checks(engine)                         # once: keep today's fit checks, nothing is read again
        from .adcheck import to_muse
        to_muse(engine)                              # unread ads (sign-in pages) wait for Muse, not skipped
        from .adcheck import low_scores_to_check
        low_scores_to_check(engine)                  # low keyword score: the ad is read and the AI decides
        from .adcheck import drop_search_pages
        drop_search_pages(engine)                    # search-result pages from alert emails are not jobs
        from .adcheck import undo_wrong_ai_skips
        undo_wrong_ai_skips(engine)                  # wrong page read / office days are not reasons to skip
    except Exception as exc:
        logging.getLogger("jobhunter").warning("Keeping fit checks failed: %s", exc)
    Worker(engine).loop()
