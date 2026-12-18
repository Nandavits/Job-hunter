"""Database tables for many users, versioned migrations and row-level security.

One shared PostgreSQL database. Jobs found on the internet (`postings`) are stored ONCE for everybody.
Everything personal (matches, profile, keys, usage, tasks) carries a `user_id`; in PostgreSQL row-level
security makes the database itself refuse to show one user's rows to another, even if the code had a bug.

The web app connects as a restricted role (jobhunter_app) that row-level security applies to; the workers
connect as the owner, because they collect for everybody. SQLite works too (tests, quick trials), without RLS.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager

from sqlalchemy import (Boolean, Column, Float, ForeignKey, Index, Integer, MetaData, String, Table, Text,
                        create_engine, select, text)
from sqlalchemy.engine import Connection, Engine

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", String(24), primary_key=True),
    Column("email", String(320), nullable=False, unique=True),
    Column("name", Text, default=""),
    Column("password_hash", Text, default=""),           # empty: signs in with Google only
    Column("google_sub", String(64), unique=True),       # Google's stable account id
    Column("email_verified", Boolean, default=False),
    Column("role", String(16), default="user"),          # user | admin
    Column("session_version", Integer, default=1),       # +1 logs the user out everywhere
    Column("region", String(16), default="germany"),     # germany | india: which job boards to search
    Column("matched_upto", Integer, default=0),          # last posting seq scored for this user
    Column("daily_tailor_limit", Integer, default=10),   # CVs + letters per day (their own AI key pays)
    Column("auto_cvs", Integer, default=3),              # CVs made by themselves for open jobs, per day
    Column("autoapply", Boolean, default=False),         # Pocket applies by itself (opt-in)
    Column("disabled", Boolean, default=False),
    Column("created_at", Float),
    Column("last_login", Float),
)

postings = Table(                                        # every job seen, once for all users
    "postings", metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("uid", String(16), nullable=False, unique=True),
    Column("source", Text), Column("external_id", Text), Column("company", Text), Column("title", Text),
    Column("location", Text), Column("url", Text), Column("apply_url", Text), Column("description", Text),
    Column("posted_at", Text), Column("remote", Boolean, default=False), Column("region", String(16)),
    Column("collected_at", Float), Column("last_seen", Float), Column("closed", Boolean, default=False),
    Column("checked_at", Float), Column("gone_count", Integer, default=0),     # expiry checks (expiry.py)
    Column("language", String(2), default="en"),        # language the ad is written in: en | de
    Column("dedupe_key", String(200), index=True),       # company|title|city: the same job from other sites
    Column("sources", Text, default=""),                 # every site this job was found on, comma-separated
    Column("via", String(40), default=""),               # for alert emails: the site that sent it (linkedin …)
)

matches = Table(                                         # one row per (user, job) worth showing that user
    "matches", metadata,
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("posting_uid", String(16), primary_key=True),
    Column("score", Integer, default=0),
    Column("excluded_reason", Text, default=""),
    Column("matched_skills", Text, default=""),
    Column("german_required", Boolean, default=False),
    Column("status", String(16), default="new"),         # new prepared applied interview offer rejected skipped
    Column("cv_key", Text, default=""),
    Column("letter_key", Text, default=""),
    Column("notes", Text, default=""),
    Column("applied_at", Text, default=""),
    Column("matched_at", Float),
    Column("ai_summary", Text, default=""),               # what the AI check found (fitcheck.py)
)
Index("ix_matches_user_status_score", matches.c.user_id, matches.c.status, matches.c.score)

profiles = Table(
    "profiles", metadata,
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("profile_yaml", Text, default=""),
    Column("config_yaml", Text, default=""),
    Column("updated_at", Float),
)

secrets_table = Table(                                   # API keys, always encrypted (security.SecretBox)
    "user_secrets", metadata,
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("name", String(32), primary_key=True),
    Column("value", Text, nullable=False),
    Column("hint", String(32), default=""),              # e.g. "Claude …a1b2" to show on the account page
    Column("updated_at", Float),
)

usage = Table(                                           # AI budget per user and day
    "usage", metadata,
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("kind", String(16), primary_key=True),
    Column("count", Integer, default=0),
)

tasks = Table(
    "tasks", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(24), nullable=False),          # collect | match | tailor
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE")),
    Column("payload", Text, default="{}"),
    Column("status", String(12), default="queued"),      # queued running done failed
    Column("priority", Integer, default=5),              # lower runs first
    Column("attempts", Integer, default=0),
    Column("max_attempts", Integer, default=4),
    Column("run_after", Float, default=0),
    Column("locked_by", String(64)),
    Column("locked_at", Float),                          # last heartbeat of the worker doing it
    Column("started_at", Float),                         # when the current attempt began
    Column("error", Text, default=""),
    Column("dedupe_key", String(120), unique=True),      # the same work is never queued twice
    Column("created_at", Float),
    Column("finished_at", Float),
)
Index("ix_tasks_ready", tasks.c.status, tasks.c.priority, tasks.c.id)

login_attempts = Table(                                  # shared by all API copies (rate limit)
    "login_attempts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("key", String(200), index=True),
    Column("at", Float, index=True),
)

invites = Table(                                         # one code per person: used once, then dead
    "invites", metadata,
    Column("code_hash", String(64), primary_key=True),   # sha256 of the code: the code itself is never stored
    Column("email", String(255), default=""),            # if set, only this email can use the code
    Column("note", String(100), default=""),
    Column("created_by", String(24)),
    Column("created_at", Float),
    Column("expires_at", Float),
    Column("used_by", String(255)),
    Column("used_at", Float),
)

ai_checks = Table(                                       # the AI's reading of an ad for one user (worker only)
    "ai_checks", metadata,
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("posting_uid", String(16), primary_key=True),
    Column("key", String(16), nullable=False),           # ad + profile fingerprint: changes -> read again
    Column("result", Text, nullable=False),
    Column("at", Float),
)

service_settings = Table(                                # service-wide settings, e.g. the mailbox it sends from
    "service_settings", metadata,
    Column("name", String(32), primary_key=True),
    Column("value", Text, nullable=False),                # encrypted (security.SecretBox) when it holds a password
    Column("hint", String(255), default=""),
    Column("updated_at", Float),
)

apply_log = Table(                                     # every automatic application attempt (Pocket)
    "apply_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("posting_uid", String(64), index=True),
    Column("at", Float),
    Column("outcome", String(16)),                       # applied, unconfirmed, blocked, skipped, error
    Column("detail", Text, default=""),
    Column("url", Text, default=""),
    Column("shot_key", Text, default=""),                # screenshot of the confirmation page (proof)
)


mcp_tokens = Table(                                      # MCP connector addresses: only a hash of each token
    "mcp_tokens", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("hint", String(8), default=""),
    Column("name", String(40), default=""),          # e.g. Claude, Muse
    Column("created_at", Float),
    Column("last_used", Float),
)

audit = Table(
    "audit_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(24)),
    Column("action", String(64)),
    Column("detail", Text, default=""),
    Column("ip", String(64), default=""),
    Column("at", Float),
)

schema_version = Table("schema_version", metadata, Column("version", Integer, primary_key=True))

notes = Table(                                          # short notes for one user, relayed by their assistant
    "notes", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(24), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("text", Text, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("answer", Text, default=""),
    Column("answered_at", Float),
    Column("dismissed_at", Float),
)

PERSONAL = ["matches", "profiles", "user_secrets", "usage", "tasks"]   # row-level security on these
APP_ROLE = "jobhunter_app"


# --------------------------------------------------------------------------- migrations
def _m1_tables(conn: Connection) -> None:
    metadata.create_all(conn)


def _m2_row_level_security(conn: Connection) -> None:
    """PostgreSQL only: the app role sees only the rows of the user set with  SET app.user_id."""
    if conn.dialect.name != "postgresql":
        return
    for table in PERSONAL:
        conn.exec_driver_sql(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql(f"DROP POLICY IF EXISTS own_rows ON {table}")
        conn.exec_driver_sql(
            f"CREATE POLICY own_rows ON {table} USING (user_id = current_setting('app.user_id', true)) "
            f"WITH CHECK (user_id = current_setting('app.user_id', true))")


def _m3_app_role(conn: Connection) -> None:
    """The restricted login the web app uses (row-level security applies to it; it cannot change tables)."""
    if conn.dialect.name != "postgresql":
        return
    password = os.environ.get("APP_DB_PASSWORD", "")
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).first()
    if not exists:
        if password:
            quoted = password.replace("'", "''")
            conn.exec_driver_sql(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{quoted}'")
        else:
            conn.exec_driver_sql(f"CREATE ROLE {APP_ROLE} NOLOGIN")
    elif password:
        quoted = password.replace("'", "''")
        conn.exec_driver_sql(f"ALTER ROLE {APP_ROLE} LOGIN PASSWORD '{quoted}'")
    db = conn.execute(text("SELECT current_database()")).scalar()
    conn.exec_driver_sql(f'GRANT CONNECT ON DATABASE "{db}" TO {APP_ROLE}')
    conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    for table in PERSONAL + ["users"]:
        conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT SELECT ON postings, schema_version TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT SELECT, INSERT, DELETE ON login_attempts TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT INSERT ON audit_log TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")


def _m4_admin_view(conn: Connection) -> None:
    """Admins see queue health without seeing anyone's tasks: an aggregate view without user data."""
    if conn.dialect.name != "postgresql":
        return
    conn.exec_driver_sql(
        "CREATE OR REPLACE VIEW queue_health AS SELECT kind, status, count(*) AS n, "
        "max(attempts) AS max_attempts FROM tasks GROUP BY kind, status")
    conn.exec_driver_sql(f"GRANT SELECT ON queue_health TO {APP_ROLE}")


def _m5_audit_returning(conn: Connection) -> None:
    """Inserting into the audit log returns the new row's id: allow reading that one column, nothing else."""
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(f"GRANT SELECT (id) ON audit_log TO {APP_ROLE}")


def _m6_invites(conn: Connection) -> None:
    """Single-use invite codes instead of one shared code."""
    invites.create(conn, checkfirst=True)
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE ON invites TO {APP_ROLE}")


def _m7_expiry_columns(conn: Connection) -> None:
    """When each job was last checked for being closed (new databases get these columns from _m1)."""
    from sqlalchemy import inspect
    have = {c["name"] for c in inspect(conn).get_columns("postings")}
    if "checked_at" not in have:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN checked_at DOUBLE PRECISION")
    if "gone_count" not in have:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN gone_count INTEGER DEFAULT 0")


def _m8_service_settings(conn: Connection) -> None:
    """The mailbox the service sends from (invites, confirmations, password resets), set on the admin page."""
    service_settings.create(conn, checkfirst=True)
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON service_settings TO {APP_ROLE}")


def _m9_ai_checks(conn: Connection) -> None:
    """The AI requirement check: results per user and job, and a summary on each match."""
    from sqlalchemy import inspect
    ai_checks.create(conn, checkfirst=True)
    if "ai_summary" not in {c["name"] for c in inspect(conn).get_columns("matches")}:
        conn.exec_driver_sql("ALTER TABLE matches ADD COLUMN ai_summary TEXT DEFAULT ''")


def _m10_ad_language(conn: Connection) -> None:
    """The language each ad is written in (for the English/German filter); existing ads are sorted once."""
    from sqlalchemy import inspect, select, update
    if "language" not in {c["name"] for c in inspect(conn).get_columns("postings")}:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN language VARCHAR(2) DEFAULT 'en'")
    from .collect import ad_language
    rows = conn.execute(select(postings.c.uid, postings.c.title, postings.c.description)).all()
    for r in rows:
        conn.execute(update(postings).where(postings.c.uid == r.uid).values(language=ad_language(r.title, r.description)))


def _m11_country_by_location(conn: Connection) -> None:
    """Jobs located in India count as India jobs, even if a Germany search found them."""
    from sqlalchemy import select, update
    from .collect import country_of
    for r in conn.execute(select(postings.c.uid, postings.c.location, postings.c.region)).all():
        right = country_of(r.location, r.region or "germany")
        if right != r.region:
            conn.execute(update(postings).where(postings.c.uid == r.uid).values(region=right))


def _m12_search_history(conn: Connection) -> None:
    """The admin page shows when the job searches ran (collect tasks hold no user data)."""
    if conn.dialect.name != "postgresql":
        return
    conn.exec_driver_sql(
        "CREATE OR REPLACE VIEW search_history AS SELECT id, kind, status, attempts, locked_at, finished_at, "
        "left(error, 300) AS error FROM tasks WHERE kind = 'collect' OR status = 'running'")
    conn.exec_driver_sql(f"GRANT SELECT ON search_history TO {APP_ROLE}")


def _m13_task_started(conn: Connection) -> None:
    """Workers stamp locked_at as a heartbeat, so the start of a task gets its own column."""
    from sqlalchemy import inspect
    if "started_at" not in {c["name"] for c in inspect(conn).get_columns("tasks")}:
        conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN started_at DOUBLE PRECISION")
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("DROP VIEW IF EXISTS search_history")
        conn.exec_driver_sql(
            "CREATE VIEW search_history AS SELECT id, kind, status, attempts, coalesce(started_at, locked_at) AS "
            "locked_at, finished_at, left(error, 300) AS error FROM tasks WHERE kind = 'collect' OR status = 'running'")
        conn.exec_driver_sql(f"GRANT SELECT ON search_history TO {APP_ROLE}")


def _m14_orphan_view(conn: Connection) -> None:
    """Admin health check: list entries whose job ad is missing (counts and dates only, no user data)."""
    if conn.dialect.name != "postgresql":
        return
    conn.exec_driver_sql(
        "CREATE OR REPLACE VIEW orphan_matches AS SELECT m.status, count(*) AS n, min(m.matched_at) AS first, "
        "max(m.matched_at) AS last, min(m.excluded_reason) AS reason FROM matches m "
        "LEFT JOIN postings p ON p.uid = m.posting_uid WHERE p.uid IS NULL GROUP BY m.status")
    conn.exec_driver_sql(f"GRANT SELECT ON orphan_matches TO {APP_ROLE}")


def _m15_reconnect_orphans(conn: Connection) -> None:
    """List entries saved under a recomputed job ID (see collect.posting_uid) point to the stored job again."""
    from sqlalchemy import and_, delete, select, update
    from .collect import job_from_posting
    orphans = conn.execute(select(matches.c.user_id, matches.c.posting_uid).select_from(
        matches.outerjoin(postings, postings.c.uid == matches.c.posting_uid)).where(postings.c.uid.is_(None))).all()
    if not orphans:
        return
    wanted = {o.posting_uid for o in orphans}
    real = {}
    for r in conn.execute(select(postings)).mappings():
        recomputed = job_from_posting({**dict(r), "uid": None}).uid
        if recomputed in wanted and recomputed != r["uid"]:
            real[recomputed] = r["uid"]
    for o in orphans:
        target = real.get(o.posting_uid)
        if not target:
            continue
        clash = conn.execute(select(matches.c.posting_uid).where(and_(
            matches.c.user_id == o.user_id, matches.c.posting_uid == target))).first()
        where = and_(matches.c.user_id == o.user_id, matches.c.posting_uid == o.posting_uid)
        if clash:                                        # already in the list under the right ID: drop the copy
            conn.execute(delete(matches).where(where))
        else:
            conn.execute(update(matches).where(where).values(posting_uid=target))


def _m16_dedupe(conn: Connection) -> None:
    """The same job from several sites is kept once: remember its company|title|city key and its sources."""
    from sqlalchemy import inspect, select, update
    from .collect import dedupe_key
    cols = {c["name"] for c in inspect(conn).get_columns("postings")}
    if "dedupe_key" not in cols:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN dedupe_key VARCHAR(200)")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_postings_dedupe_key ON postings (dedupe_key)")
    if "sources" not in cols:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN sources TEXT DEFAULT ''")
    rows = conn.execute(select(postings.c.uid, postings.c.company, postings.c.title, postings.c.location,
                               postings.c.source).where(postings.c.dedupe_key.is_(None))).all()
    for r in rows:
        conn.execute(update(postings).where(postings.c.uid == r.uid).values(
            dedupe_key=dedupe_key(r.company, r.title, r.location), sources=r.source or ""))


def _m17_merge_old_duplicates(conn: Connection) -> None:
    """Jobs saved before duplicates were merged: keep one per company|title|city (the company's own site if
    any, else the first found); the copies close, their sources join the one kept, and an open list entry
    for a copy is set aside as a duplicate (applied/interview entries stay as they are)."""
    from sqlalchemy import and_, select, update
    from .collect import OFFICIAL
    rows = conn.execute(select(postings.c.uid, postings.c.dedupe_key, postings.c.source, postings.c.sources,
                               postings.c.seq).where(and_(postings.c.closed.is_(False),
                                                          postings.c.dedupe_key.isnot(None),
                                                          ~postings.c.dedupe_key.like("|%")))
                        .order_by(postings.c.seq)).all()
    groups: dict = {}
    for r in rows:
        groups.setdefault(r.dedupe_key, []).append(r)
    for key, group in groups.items():
        if len(group) < 2:
            continue
        keep = next((r for r in group if r.source in OFFICIAL), group[0])
        srcs = []
        for r in [keep] + [r for r in group if r is not keep]:
            srcs += [s for s in (r.sources or r.source or "").split(",") if s]
        conn.execute(update(postings).where(postings.c.uid == keep.uid).values(sources=",".join(dict.fromkeys(srcs))))
        for r in group:
            if r is keep:
                continue
            conn.execute(update(postings).where(postings.c.uid == r.uid).values(closed=True))
            conn.execute(update(matches).where(and_(matches.c.posting_uid == r.uid,
                                                    matches.c.status.in_(["new", "prepared", "skipped"])))
                         .values(status="skipped", excluded_reason="duplicate: the same job from another site is in your list"))


def _m18_via(conn: Connection) -> None:
    """Alert-email jobs remember which site's email they came from."""
    from sqlalchemy import inspect
    if "via" not in {c["name"] for c in inspect(conn).get_columns("postings")}:
        conn.exec_driver_sql("ALTER TABLE postings ADD COLUMN via VARCHAR(40) DEFAULT ''")


def _m19_unhide_short_ads(conn: Connection) -> None:
    """Jobs hidden only because their ad text was short come back: they are scored again with today's rules
    (a short ad no longer hides a job). Statuses you set and jobs with a CV are never touched."""
    from sqlalchemy import and_, delete, func, select, update
    gone = conn.execute(delete(matches).where(and_(
        matches.c.status == "skipped", matches.c.excluded_reason == "no ad text to check skills and experience",
        matches.c.cv_key == ""))).rowcount
    if gone:
        last = conn.execute(select(func.max(postings.c.seq))).scalar() or 0
        back = max(0, last - 6000)
        conn.execute(update(users).where(users.c.matched_upto > back).values(matched_upto=back))


def _m20_mcp_tokens(conn: Connection) -> None:
    """The MCP connector: a table of token hashes the web app may read and change."""
    mcp_tokens.create(conn, checkfirst=True)
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_tokens TO {APP_ROLE}")



def _m21_auto_cvs_and_named_connectors(conn: Connection) -> None:
    """Each person sets how many CVs are made by themselves per day; connector addresses get names (Claude, Muse)."""
    from sqlalchemy import inspect
    if "auto_cvs" not in {c["name"] for c in inspect(conn).get_columns("users")}:
        conn.exec_driver_sql("ALTER TABLE users ADD COLUMN auto_cvs INTEGER DEFAULT 3")
    if "name" not in {c["name"] for c in inspect(conn).get_columns("mcp_tokens")}:
        conn.exec_driver_sql("ALTER TABLE mcp_tokens ADD COLUMN name VARCHAR(40) DEFAULT ''")



def _m22_clean_locations(conn: Connection) -> None:
    """Locations that held page code ('Berlin (<ul style=...>') keep only the place."""
    from sqlalchemy import or_, update
    from ..models import clean_location
    from .collect import dedupe_key
    rows = conn.execute(select(postings.c.uid, postings.c.location, postings.c.company, postings.c.title).where(
        or_(postings.c.location.like("%<%"), postings.c.location.like("%&lt;%")))).all()
    for uid, loc, company, title in rows:
        place = clean_location(loc)
        conn.execute(update(postings).where(postings.c.uid == uid).values(
            location=place, dedupe_key=dedupe_key(company or "", title or "", place)))



def _m23_autoapply(conn: Connection) -> None:
    """Pocket applies by itself: an opt-in switch per person and a log of every attempt (own rows only)."""
    from sqlalchemy import inspect
    if "autoapply" not in {c["name"] for c in inspect(conn).get_columns("users")}:
        conn.exec_driver_sql("ALTER TABLE users ADD COLUMN autoapply BOOLEAN DEFAULT FALSE")
    apply_log.create(conn, checkfirst=True)
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("ALTER TABLE apply_log ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql("DROP POLICY IF EXISTS own_rows ON apply_log")
        conn.exec_driver_sql("CREATE POLICY own_rows ON apply_log USING (user_id = current_setting('app.user_id', true)) "
                             "WITH CHECK (user_id = current_setting('app.user_id', true))")
        conn.exec_driver_sql(f"GRANT SELECT ON apply_log TO {APP_ROLE}")



def _m24_first_test_run(conn: Connection) -> None:
    """The first test run (14 Dec) was logged before test results got their own name; nothing had run for real
    yet (automatic applying was off for everyone), so every entry so far is a test result."""
    conn.execute(text("UPDATE apply_log SET outcome = 'test-' || outcome WHERE outcome NOT LIKE :p"), {"p": "test%"})


def _m25_task_failures(conn: Connection) -> None:
    """The admin page shows when and why tasks failed: only the kind, the time and the error line (no user, no job)."""
    if conn.dialect.name != "postgresql":
        return
    conn.exec_driver_sql(
        "CREATE OR REPLACE VIEW task_failures AS SELECT id, kind, finished_at, left(error, 300) AS error "
        "FROM tasks WHERE status = 'failed'")
    conn.exec_driver_sql(f"GRANT SELECT ON task_failures TO {APP_ROLE}")


def _m26_notes(conn: Connection) -> None:
    """Notes for one user that their assistant relays (own rows only, like apply_log)."""
    notes.create(conn, checkfirst=True)
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("ALTER TABLE notes ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql("DROP POLICY IF EXISTS own_rows ON notes")
        conn.exec_driver_sql("CREATE POLICY own_rows ON notes USING (user_id = current_setting('app.user_id', true)) "
                             "WITH CHECK (user_id = current_setting('app.user_id', true))")
        conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE ON notes TO {APP_ROLE}")
        conn.exec_driver_sql(f"GRANT USAGE, SELECT ON SEQUENCE notes_id_seq TO {APP_ROLE}")


MIGRATIONS = [_m1_tables, _m2_row_level_security, _m3_app_role, _m4_admin_view, _m5_audit_returning, _m6_invites,
              _m7_expiry_columns, _m8_service_settings, _m9_ai_checks, _m10_ad_language, _m11_country_by_location,
              _m12_search_history, _m13_task_started,
              _m14_orphan_view, _m15_reconnect_orphans,
              _m16_dedupe, _m17_merge_old_duplicates, _m18_via,
              _m19_unhide_short_ads, _m20_mcp_tokens, _m21_auto_cvs_and_named_connectors, _m22_clean_locations, _m23_autoapply, _m24_first_test_run,
              _m25_task_failures, _m26_notes]


def migrate(engine: Engine) -> int:
    """Bring the database up to the newest version (safe to run every start). Returns the version."""
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":                 # two copies starting at once: one migrates
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(4711)")
        schema_version.create(conn, checkfirst=True)
        current = conn.execute(select(schema_version.c.version).order_by(schema_version.c.version.desc())).scalar() or 0
        for number, step in enumerate(MIGRATIONS, start=1):
            if number > current:
                step(conn)
                conn.execute(schema_version.insert().values(version=number))
                current = number
    return current


# --------------------------------------------------------------------------- connections
def database_url(app: bool = False) -> str:
    """APP_DATABASE_URL for the web app (restricted role), DATABASE_URL for workers/migrations."""
    if app and os.environ.get("APP_DATABASE_URL"):
        return os.environ["APP_DATABASE_URL"]
    url = os.environ.get("MULTI_DATABASE_URL") or os.environ.get("DATABASE_URL", "")
    if url:
        return url
    from ..config import ROOT
    folder = ROOT / "data" / "multi"
    folder.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{folder / 'jobhunter-multi.db'}"


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, future=True, connect_args={"check_same_thread": False, "timeout": 30})
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _fk(dbapi, _):                                    # SQLite: honour ON DELETE CASCADE
            dbapi.execute("PRAGMA foreign_keys=ON")
            dbapi.execute("PRAGMA journal_mode=WAL")
        return engine
    # a small pool per API copy: 4 copies × (5+5) stays far below PostgreSQL's 100 connections
    return create_engine(url, future=True, pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=1800)


@contextmanager
def as_user(engine: Engine, user_id: str):
    """A transaction in which the database only shows this user's personal rows (PostgreSQL RLS).
    Queries should still filter by user_id: the database check is the second lock on the door."""
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": user_id})
        yield conn


def now() -> float:
    return time.time()
