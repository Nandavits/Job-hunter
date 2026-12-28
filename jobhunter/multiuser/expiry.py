"""Expired jobs leave everybody's list.

Runs after every search round (every 30 minutes), for jobs that are still open in at least one list:

1. Too old: posted (or first seen) longer ago than the user's  max_job_age_days  (45 days if not set;
   graduate programmes get longer, as on the laptop).
2. Closed: the company's job board no longer lists the job, or the ad page says it no longer accepts
   applications, or LinkedIn removed the ad (counted only when seen twice, 12+ hours apart).
   Each job is checked at most every 12 hours, a limited number per round, so sites are not hammered.

Only definite answers count: a site that can't be reached leaves the job open. Jobs you already applied
for (or have an interview for) are never touched, only "new" and "prepared" ones.
"""
from __future__ import annotations

import logging
import time

import yaml
from sqlalchemy import and_, select, update
from sqlalchemy.engine import Engine

from .schema import matches, now, postings, profiles, users

log = logging.getLogger("jobhunter")

OPEN = ("new", "prepared")
DEFAULT_MAX_AGE = 45
RECHECK = 12 * 3600
CHECKS_PER_ROUND = 60
# Jobs that cannot be checked automatically (the site forbids robots to open their links, and its search
# cannot confirm a single job) leave the lists sooner: such listings close within days.
UNCHECKABLE_SOURCES = ("englishjobs",)
UNCHECKABLE_MAX_AGE = 14


def _age_limit(config_yaml: str, title: str) -> int:
    from ..filters import GRADUATE_MAX_AGE, is_graduate_programme
    try:
        search = (yaml.safe_load(config_yaml or "") or {}).get("search") or {}
    except yaml.YAMLError:
        search = {}
    limit = int(search.get("max_job_age_days") or DEFAULT_MAX_AGE)
    if is_graduate_programme(title or "", search):
        limit = max(limit, int(search.get("graduate_max_age_days", GRADUATE_MAX_AGE)))
    return limit


def _age_days(posted_at: str, collected_at: float | None) -> int | None:
    from ..dates import age_days
    if posted_at:
        return age_days(posted_at)
    if collected_at:
        return int((now() - collected_at) // 86400)
    return None


def _close(conn, uid: str, reason: str, user_id: str | None = None) -> int:
    """Move the job out of open lists (one user's, or everybody's when the job itself is closed)."""
    where = [matches.c.posting_uid == uid, matches.c.status.in_(OPEN)]
    if user_id:
        where.append(matches.c.user_id == user_id)
    else:
        conn.execute(update(postings).where(postings.c.uid == uid).values(closed=True))
    return conn.execute(update(matches).where(and_(*where)).values(status="skipped", excluded_reason=reason)).rowcount


def close_reported(engine: Engine, posting: str, reason: str = "job closed (reported expired by a user)") -> int:
    """Somebody opened the job and it is gone: it leaves every open list."""
    with engine.begin() as conn:
        return _close(conn, posting, reason)


def close_expired(engine: Engine, session=None, checks: int = CHECKS_PER_ROUND, pause: float = 1.5) -> dict:
    from .. import linkcheck
    with engine.connect() as conn:
        rows = conn.execute(
            select(matches.c.user_id, matches.c.score, matches.c.notes, profiles.c.config_yaml, postings.c.uid, postings.c.title,
                   postings.c.source,
                   postings.c.url, postings.c.apply_url, postings.c.posted_at, postings.c.collected_at,
                   postings.c.checked_at, postings.c.gone_count)
            .join(postings, postings.c.uid == matches.c.posting_uid)
            .join(users, users.c.id == matches.c.user_id)
            .outerjoin(profiles, profiles.c.user_id == matches.c.user_id)
            .where(and_(matches.c.status.in_(OPEN), postings.c.closed.is_(False)))).mappings().all()
    result = {"too_old": 0, "closed": 0, "checked": 0}

    # 1. too old for this user
    with engine.begin() as conn:
        for r in rows:
            if "status: skipped → " in (r["notes"] or ""):       # the person opened it again on purpose, knowing its date
                continue
            age = _age_days(r["posted_at"] or "", r["collected_at"])
            limit = _age_limit(r["config_yaml"] or "", r["title"])
            if r["source"] in UNCHECKABLE_SOURCES:
                limit = min(limit, UNCHECKABLE_MAX_AGE)
            if age is not None and age > limit:
                result["too_old"] += _close(conn, r["uid"], f"expired: posted {age} days ago (limit {limit})",
                                            user_id=r["user_id"])

    # 2. closed by the company: check each job once, best-scored first, at most every 12 hours
    due: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: -(r["score"] or 0)):
        if r["uid"] not in due and (not r["checked_at"] or now() - r["checked_at"] > RECHECK):
            due[r["uid"]] = r
    if not due or checks <= 0:
        return result
    if session is None:
        from ..collectors.base import make_session
        session = make_session()
    cache: dict = {}
    for r in list(due.values())[:checks]:
        reason, gone = "", int(r["gone_count"] or 0)
        try:
            if r["apply_url"] and linkcheck.is_closed(session, r["apply_url"], cache):
                reason = linkcheck.CLOSED
            else:
                for url in dict.fromkeys(u for u in (r["url"], r["apply_url"]) if u):
                    if "linkedin.com" in url and pause:
                        time.sleep(pause)                       # be gentle with LinkedIn
                    state = linkcheck.ad_state(session, url)
                    if state == "closed":
                        reason = linkcheck.AD_CLOSED
                        break
                    if state == "gone":
                        if gone:                                # gone twice, 12+ hours apart
                            reason = linkcheck.AD_REMOVED
                            break
                        gone = 1
        except Exception as exc:                                # can't tell: the job stays open
            log.debug("Check of %s failed: %s", r["uid"], exc)
        result["checked"] += 1
        with engine.begin() as conn:
            conn.execute(update(postings).where(postings.c.uid == r["uid"]).values(checked_at=now(), gone_count=gone))
            if reason:
                _close(conn, r["uid"], reason)
                result["closed"] += 1
    if result["too_old"] or result["closed"]:
        log.info("Expired jobs left the lists: %d too old, %d closed (%d checked)",
                 result["too_old"], result["closed"], result["checked"])
    return result
