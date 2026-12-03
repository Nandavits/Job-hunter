"""Job storage (SQLite by default, PostgreSQL via DATABASE_URL) and the application tracker."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (Boolean, Column, Integer, MetaData, String, Table, Text, create_engine,
                        func, select, update)

from .dedupe import APPLIED_STATUSES, same_job
from .models import Job

metadata = MetaData()

jobs_table = Table(
    "jobs", metadata,
    Column("uid", String(16), primary_key=True),
    Column("source", Text, nullable=False),
    Column("external_id", Text, nullable=False),
    Column("company", Text),
    Column("title", Text),
    Column("location", Text),
    Column("url", Text),
    Column("apply_url", Text),
    Column("description", Text),
    Column("posted_at", Text),
    Column("remote", Boolean, default=False),
    Column("score", Integer, default=0),
    Column("german_required", Boolean, default=False),
    Column("excluded_reason", Text, default=""),
    Column("matched_skills", Text, default=""),
    Column("collected_at", Text),
    # application tracking
    Column("status", Text, default="new"),   # new | prepared | applied | interview | offer | rejected | skipped
    Column("cv_path", Text, default=""),
    Column("letter_path", Text, default=""),
    Column("applied_at", Text, default=""),
    Column("notes", Text, default=""),
)

STATUSES = ["new", "prepared", "applied", "interview", "offer", "rejected", "skipped"]
TRACKER_COLUMNS = ["uid", "status", "score", "company", "title", "location", "posted_at", "source",
                   "application_url", "matched_skills", "cv_path", "letter_path", "applied_at", "notes"]


class Store:
    def __init__(self, url: str):
        self.engine = create_engine(url, future=True)
        metadata.create_all(self.engine)
        self._upgrade_columns()

    def _upgrade_columns(self) -> None:
        """Databases created by v0.1 had length-limited text columns; widen them (Postgres only)."""
        if self.engine.dialect.name != "postgresql":
            return
        with self.engine.begin() as conn:
            for col in jobs_table.columns:
                if isinstance(col.type, Text):
                    conn.exec_driver_sql(f'ALTER TABLE jobs ALTER COLUMN "{col.name}" TYPE TEXT')

    def save(self, jobs: list[Job]) -> list[str]:
        """Insert jobs not seen before (by uid). Returns uids of newly inserted jobs."""
        new_uids = []
        with self.engine.begin() as conn:
            existing = {r[0]: r[1] for r in conn.execute(select(jobs_table.c.uid, jobs_table.c.posted_at))}
            for job in jobs:
                if job.uid in existing:
                    if job.posted_at and not existing[job.uid]:     # date known now (older rows had none)
                        conn.execute(update(jobs_table).where(jobs_table.c.uid == job.uid)
                                     .values(posted_at=job.posted_at))
                        existing[job.uid] = job.posted_at
                    continue
                row = job.to_row()
                row = {k: v for k, v in row.items() if k in jobs_table.c}
                row["status"] = "skipped" if job.excluded_reason else "new"
                conn.execute(jobs_table.insert().values(**row))
                existing[job.uid] = job.posted_at
                new_uids.append(job.uid)
        return new_uids

    def import_from(self, other_url: str) -> int:
        """Copy jobs that exist only in another job list (e.g. the data/jobs.db file the terminal used while
        Docker was off) into this one, with their status and documents. Returns how many were added."""
        from sqlalchemy import create_engine, insert, select
        other = create_engine(other_url, future=True)
        try:
            with other.connect() as src:
                rows = [dict(r._mapping) for r in src.execute(select(jobs_table))]
        except Exception:
            return 0
        finally:
            other.dispose()
        with self.engine.begin() as conn:
            have = {r[0] for r in conn.execute(select(jobs_table.c.uid))}
            new = [r for r in rows if r["uid"] not in have]
            cols = set(jobs_table.c.keys())
            for r in new:
                conn.execute(insert(jobs_table).values({k: v for k, v in r.items() if k in cols}))
        return len(new)

    def get(self, uid: str) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(jobs_table).where(jobs_table.c.uid.startswith(uid))).mappings().first()
            return dict(row) if row else None

    def list(self, status: str | None = None, limit: int = 50, include_skipped: bool = False) -> list[dict]:
        query = select(jobs_table)
        if status:
            query = query.where(jobs_table.c.status == status)
        elif not include_skipped:
            query = query.where(jobs_table.c.status != "skipped")
        query = query.order_by(jobs_table.c.collected_at.desc(), jobs_table.c.score.desc()).limit(limit)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(query).mappings()]

    def update(self, uid: str, **values) -> None:
        if values.get("status") == "applied" and not values.get("applied_at"):
            values["applied_at"] = datetime.now(timezone.utc).date().isoformat()
        with self.engine.begin() as conn:
            conn.execute(update(jobs_table).where(jobs_table.c.uid == uid).values(**values))

    def find_same_job(self, company: str, title: str, exclude_uid: str = "") -> list[dict]:
        """Other stored jobs that are the same role at the same company (reposts, other job boards)."""
        query = select(jobs_table).where(jobs_table.c.status != "skipped")
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(query).mappings()]
        return [r for r in rows if r["uid"] != exclude_uid and same_job(company, title, r["company"], r["title"])]

    def applied_versions(self, job: dict) -> list[dict]:
        return [r for r in self.find_same_job(job["company"], job["title"], job["uid"])
                if r["status"] in APPLIED_STATUSES]

    def mark_applied(self, uid: str) -> int:
        """Mark a job applied and retire open copies of the same role. Returns how many copies were retired."""
        self.update(uid, status="applied")
        job = self.get(uid)
        copies = [r for r in self.find_same_job(job["company"], job["title"], uid) if r["status"] in ("new", "prepared")]
        for r in copies:
            self.update(r["uid"], status="skipped", excluded_reason=f"same job as {uid[:8]}, already applied")
        return len(copies)

    def top_open(self, limit: int = 5) -> list[dict]:
        """Best open jobs with a real ad (light query: only the columns a summary needs)."""
        c = jobs_table.c
        query = (select(c.uid, c.company, c.title, c.location, c.score, c.status)
                 .where(c.status.in_(["new", "prepared"]))
                 .where(func.length(func.coalesce(c.description, "")) >= 100)
                 .order_by(c.score.desc()).limit(limit))
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(query).mappings()]

    def stats(self) -> dict:
        with self.engine.connect() as conn:
            rows = conn.execute(select(jobs_table.c.status, func.count()).group_by(jobs_table.c.status))
            return {status: count for status, count in rows}

    def export_tracker(self, path: Path) -> Path:
        """Write the tracker CSV (open it in Excel / Google Sheets)."""
        rows = self.list(limit=10_000)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=TRACKER_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                row["application_url"] = row.get("apply_url") or row.get("url")
                writer.writerow(row)
        return path


def import_jobs(store: "Store", sqlite_file: str | Path) -> int:
    """Copy jobs and applications from an older Job Hunter database file (the version without Docker)
    into this one. Jobs that are already here are left alone. Document paths are pointed at this
    folder's output/ (copy the old output folder across too)."""
    import re
    from sqlalchemy import select
    old = create_engine(f"sqlite:///{Path(sqlite_file)}", future=True)
    columns = {c.name for c in jobs_table.columns}
    added = 0
    with old.connect() as src, store.engine.begin() as dst:
        have = {r[0] for r in dst.execute(select(jobs_table.c.uid))}
        for row in src.execute(select(jobs_table)).mappings():
            if row["uid"] in have:
                continue
            values = {k: v for k, v in row.items() if k in columns}
            for key in ("cv_path", "letter_path"):
                path = (values.get(key) or "").replace("\\", "/")
                m = re.search(r"/output/(.+)$", path)
                values[key] = f"/app/output/{m.group(1)}" if m else values.get(key) or ""
            dst.execute(jobs_table.insert().values(**values))
            added += 1
    return added
