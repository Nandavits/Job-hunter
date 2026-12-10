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

from . import queue
from .collect import SLOT, run_collect, run_match
from .fitcheck import run_fitcheck
from .files import make_files
from .schema import make_engine, database_url, migrate, now
from .security import SecretBox
from .tailoring import OverBudget, run_tailor

log = logging.getLogger("jobhunter")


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


class Worker:
    def __init__(self, engine=None, files=None, box=None, name: str | None = None, kinds=None, handlers=None):
        self.engine = engine or make_engine(database_url())
        self.files = files or make_files()
        self.box = box or SecretBox()
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        env_kinds = [k.strip() for k in os.environ.get("MULTI_WORKER_KINDS", "").split(",") if k.strip()]
        self.kinds = kinds or env_kinds or None       # e.g. "tailor": a fast lane only for CVs + letters
        self.stopping = False
        self.handlers = {
            "collect": lambda t: run_collect(self.engine, box=self.box, check_expiry=True),
            "match": lambda t: run_match(self.engine, t["user_id"]),
            "fitcheck": lambda t: run_fitcheck(self.engine, self.box, t["user_id"]),
            "tailor": lambda t: run_tailor(self.engine, self.files, self.box, t["user_id"], t["payload"]["posting"], auto=bool(t["payload"].get("auto"))),
            **(handlers or {}),
        }

    def run_one(self) -> bool:
        """Do one task if there is one. Returns whether a task was done."""
        task = queue.claim(self.engine, self.name, self.kinds)
        if not task:
            return False
        started = time.monotonic()
        try:
            result = self.handlers[task["kind"]](task)
            queue.done(self.engine, task["id"])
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
        return True

    def loop(self, idle_sleep: float = 5.0) -> None:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        log.info("Worker %s started", self.name)
        last_house = 0.0
        while not self.stopping:
            if time.monotonic() - last_house > 60:          # housekeeping once a minute
                last_house = time.monotonic()
                try:
                    if os.environ.get("MULTI_NO_SCHEDULE") != "1":      # load tests: no real job search
                        schedule_due(self.engine)
                    queue.requeue_stale(self.engine)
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
    Worker(engine).loop()
