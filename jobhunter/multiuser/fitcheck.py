"""Can you really apply? The AI reads each open job's WHOLE ad against your profile (with your own key).

Keyword scores only count tools. This check (the same rules as on the laptop, see jobhunter/aicheck.py)
reads what the ad REQUIRES and hides a job when:
  * a required skill, tool or degree is missing from your profile (nice-to-haves never hide a job;
    "AWS, Azure or GCP" counts as one requirement);
  * it asks for more years of experience than your  max_years_experience  setting;
  * it asks for more German than  german_ads_up_to  allows;
  * you are not eligible (citizenship, security clearance, must live elsewhere).
The jobs that pass get the AI's score, and only those get a CV and letter.

Each job is read once; the result is stored with the match and read again only when the ad or your
profile changes. Settings changes (years, German) are applied again for free. A daily limit per user
(MULTI_DAILY_CHECKS, default 100) keeps the cost on your key small: about 1-2 cents per ad.
"""
from __future__ import annotations

import yaml

import json
import logging
import os

from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import Engine

from ..filters import COURSE, is_course
from ..models import is_snippet
from .collect import use_budget, user_settings
from .queue import enqueue
from .schema import ai_checks, matches, mcp_tokens, now, postings, profiles, secrets_table

log = logging.getLogger("jobhunter")

OPEN = ("new", "prepared")
NEEDS_READING = "Muse, please read"      # excluded_reason of an OPEN job whose ad the user's assistant has to read
PER_TASK = 15
DAILY = int(os.environ.get("MULTI_DAILY_CHECKS", "100"))      # Sonnet: about 1-2 cents per ad, at most ~$2 a day
MODEL = os.environ.get("MULTI_CHECK_MODEL", "")          # "" = aicheck.MODEL


def _job(row) -> dict:
    return {"uid": row["uid"], "title": row["title"] or "", "company": row["company"] or "",
            "description": row["description"] or ""}


def reads_ads(engine: Engine, user_id: str, days: int = 7) -> bool:
    """Does an assistant (Muse, Claude ...) use this person's connector? Then it can open an ad that Job Hunter only
    knows the beginning of. Without one such a job must not wait for a reader who never comes."""
    with engine.connect() as conn:
        last = conn.execute(select(func.max(mcp_tokens.c.last_used)).where(mcp_tokens.c.user_id == user_id)).scalar()
    return bool(last) and last > now() - days * 86400


def _wait_for_reader(engine: Engine, user_id: str) -> None:
    from .schema import users
    with engine.begin() as conn:
        if conn.execute(select(users.c.role).where(users.c.id == user_id)).scalar() == "admin":
            return                                                 # adcheck.check_open looks for the ad itself
        short = select(postings.c.uid).where(and_(postings.c.closed.is_(False),
                                                  func.length(func.coalesce(postings.c.description, "")) <= 200))
        conn.execute(update(matches).where(and_(
            matches.c.user_id == user_id, matches.c.status == "new", func.coalesce(matches.c.excluded_reason, "") == "",
            matches.c.posting_uid.in_(short))).values(
            excluded_reason=f"{NEEDS_READING} (Job Hunter only has a few words of this ad)"))


def rekey_checks(engine: Engine) -> int:
    """Once after the 'k2' fingerprint: checks made with today's profile keep counting (no paid re-reading)."""
    from .. import aicheck
    moved = 0
    with engine.connect() as conn:
        profs = {r["user_id"]: r for r in conn.execute(select(profiles.c.user_id, profiles.c.profile_yaml,
                                                              profiles.c.config_yaml)).mappings()}
        rows = [dict(r) for r in conn.execute(
            select(ai_checks.c.user_id, ai_checks.c.posting_uid, ai_checks.c.key, postings.c.uid, postings.c.title,
                   postings.c.company, postings.c.description)
            .join(postings, postings.c.uid == ai_checks.c.posting_uid)).mappings()]
    cache = {}
    for row in rows:
        prof = profs.get(row["user_id"])
        if not prof or not prof["profile_yaml"]:
            continue
        if row["user_id"] not in cache:
            cache[row["user_id"]] = user_settings(prof["profile_yaml"], prof["config_yaml"]).profile
        profile = cache[row["user_id"]]
        if row["key"] == aicheck.legacy_key_for(row, profile):
            with engine.begin() as conn:
                conn.execute(update(ai_checks).where(and_(ai_checks.c.user_id == row["user_id"],
                                                          ai_checks.c.posting_uid == row["posting_uid"]))
                             .values(key=aicheck.key_for(row, profile)))
            moved += 1
    if moved:
        log.info("Kept %d AI fit checks under the new fingerprint", moved)
    return moved


def run_fitcheck(engine: Engine, box, user_id: str, *, client=None, only: str | None = None,
                 whole: bool = False) -> dict:
    """whole: the text of the job `only` is the whole ad (the assistant just sent it), however short it is."""
    from .. import aicheck
    with engine.connect() as conn:
        prof = conn.execute(select(profiles).where(profiles.c.user_id == user_id)).mappings().first()
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).scalar()
        mine = yaml.safe_load(prof["config_yaml"] or "") if prof else {}
        recheck_low = bool(((mine or {}).get("search") or {}).get("ai_recheck_low_scores"))   # the AI decides
        rows = [dict(r) for r in conn.execute(
            select(matches.c.posting_uid, matches.c.status, matches.c.excluded_reason, matches.c.score,
                   ai_checks.c.result.label("ai_check"), ai_checks.c.key.label("ai_key"),
                   postings.c.uid, postings.c.title, postings.c.company, postings.c.description)
            .join(postings, postings.c.uid == matches.c.posting_uid)
            .outerjoin(ai_checks, and_(ai_checks.c.user_id == matches.c.user_id,
                                       ai_checks.c.posting_uid == matches.c.posting_uid))
            .where(and_(matches.c.user_id == user_id, postings.c.closed.is_(False),
                        (postings.c.uid == only) if only else True,
                        (matches.c.status.in_(OPEN)) |
                        ((matches.c.status == "skipped") & matches.c.excluded_reason.like("low match score%")
                         & recheck_low),       # a keyword-score skip is provisional until the AI has decided once
                        func.length(func.coalesce(postings.c.description, "")) >= 200))
            .order_by(matches.c.score.desc())).mappings()]
    if not prof or not (sealed or client):
        return {"skipped": "no profile or no AI key"}
    settings = user_settings(prof["profile_yaml"], prof["config_yaml"])
    search, profile = settings.search, settings.profile
    search = {**search, "_profile": profile}                  # similar tools from the profile count in the check
    api_key = box.open(sealed) if sealed else ""
    result = {"read": 0, "hidden": 0, "shown_again": 0, "rescored": 0, "budget_left": True}

    reader = reads_ads(engine, user_id)
    if reader and not only:              # a few words only: the owner's jobs are looked up by the ad check first, for
        _wait_for_reader(engine, user_id)                          # everybody else the assistant reads the ad
    if reader and not only:              # these wait until the assistant has read the whole ad; when a longer text came
        rows = [r for r in rows if not ((r["excluded_reason"] or "").startswith(NEEDS_READING)     # from another site, or
                                        and is_snippet(r["description"]))]                          # nobody reads: checked

    def apply(row: dict, data: dict) -> None:
        v = aicheck.verdict(data, search)
        values = {"ai_summary": aicheck.summary(data, search)[:500], "score": v["score"],
                  "matched_skills": ",".join(v["have"])[:2000]}
        if v["skip"].startswith(aicheck.NOT_THE_AD) and row["status"] in (*OPEN, "skipped"):
            # the page read was not the ad (e.g. an Adzuna page): Muse reads it with the user's login instead
            values.update(status="new", ai_summary="",
                          excluded_reason=f"{NEEDS_READING} (the page Job Hunter read was not the job ad)")
            result["for_muse"] = result.get("for_muse", 0) + 1
        elif v["skip"] and row["status"] in OPEN:
            values.update(status="skipped", excluded_reason=v["skip"])
            result["hidden"] += 1
        elif not v["skip"] and row["status"] in ("new", "skipped") and reader and not whole \
                and is_snippet(row["description"]):
            # it fits as far as the first lines go: the whole ad decides (level of German, years, tools), and the CV
            # and letter are written from the whole ad
            values.update(status="new", ai_summary="", excluded_reason=f"{NEEDS_READING} (Job Hunter only has the beginning of this ad)")
            result["for_muse"] = result.get("for_muse", 0) + 1
        elif not v["skip"] and row["status"] == "skipped":          # your profile or settings changed
            values.update(status="new", excluded_reason="")
            result["shown_again"] += 1
        elif row["status"] == "skipped":
            values["excluded_reason"] = v["skip"]
        else:
            result["rescored"] += 1
            if (row["excluded_reason"] or "").startswith(NEEDS_READING):       # read and checked: it no longer waits
                values["excluded_reason"] = ""
        with engine.begin() as conn:
            conn.execute(update(matches).where(and_(matches.c.user_id == user_id,
                                                    matches.c.posting_uid == row["uid"])).values(**values))
        row.update(status=values.get("status", row["status"]), score=v["score"], passed=not v["skip"])

    todo = []
    for row in rows:
        key = aicheck.key_for(row, profile)
        if row["ai_check"] and row["ai_key"] == key:
            try:
                apply(row, json.loads(row["ai_check"]))          # settings may have changed: free
            except ValueError:
                todo.append(row)
        else:                                                   # new ad, or your profile changed
            todo.append(row)
    todo.sort(key=lambda r: r["status"] not in OPEN)            # open jobs first, then ones hidden earlier
    for row in todo[:PER_TASK]:
        if is_course(row["description"]) and row["status"] in OPEN:      # e.g. an ad the assistant sent: no AI needed
            with engine.begin() as conn:
                conn.execute(update(matches).where(and_(matches.c.user_id == user_id,
                                                        matches.c.posting_uid == row["uid"]))
                             .values(status="skipped", excluded_reason=COURSE))
            result["hidden"] += 1
            continue
        if not only and not use_budget(engine, user_id, kind="check", limit=DAILY):   # asked for: no daily cap
            result["budget_left"] = False
            break
        data = aicheck.read_ad(row, profile, api_key, MODEL, client)
        result["read"] += 1
        if data:
            with engine.begin() as conn:
                conn.execute(ai_checks.delete().where(and_(ai_checks.c.user_id == user_id,
                                                           ai_checks.c.posting_uid == row["uid"])))
                conn.execute(ai_checks.insert().values(user_id=user_id, posting_uid=row["uid"], at=now(),
                                                       key=aicheck.key_for(row, profile),
                                                       result=json.dumps(data, ensure_ascii=False)))
            apply(row, data)
    with engine.begin() as conn:
        if len(todo) > PER_TASK and result["budget_left"]:          # more to read: continue in a new task
            enqueue(conn, "fitcheck", {}, user_id, priority=5, dedupe_key=f"fitcheck:{user_id}:{int(now() // 60)}")
    from .tailoring import queue_auto_cvs
    result["cvs_queued"] = 0 if only else queue_auto_cvs(engine, user_id)
    log.info("Fit check for %s: %s", user_id, result)
    return result


AD_MIN, AD_MAX = 300, 30000


def save_ad_text(engine: Engine, box, user_id: str, posting_uid: str, text: str, *, client=None) -> dict:
    """The full ad an assistant read (e.g. on LinkedIn, with the user's own login) for a job whose ad Job Hunter
    could not read itself. It fills the shared ad only where it is still a snippet, then checks this job now."""
    text = " ".join(str(text or "").split())[:AD_MAX]
    if len(text) < AD_MIN:
        return {"skipped": "too short to be a full ad"}
    if is_snippet(text):                       # this IS all there is: it must not count as a piece again
        text = text.rstrip(" .…") + "."
    with engine.begin() as conn:
        mine = conn.execute(select(matches.c.status).where(and_(matches.c.user_id == user_id,
                                                                matches.c.posting_uid == posting_uid))).first()
        if not mine:
            return {"skipped": "not in this user's list"}
        current = conn.execute(select(postings.c.description).where(postings.c.uid == posting_uid)).scalar() or ""
        waiting = conn.execute(select(matches.c.excluded_reason).where(and_(
            matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))).scalar() or ""
        if (is_snippet(current) or waiting.startswith(NEEDS_READING)) and len(text) > 200:
            conn.execute(update(postings).where(postings.c.uid == posting_uid).values(description=text))
        conn.execute(update(matches).where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid,
                                                matches.c.excluded_reason.like(NEEDS_READING + "%")))
                     .values(excluded_reason=""))                 # read now: the fit check decides
    return run_fitcheck(engine, box, user_id, client=client, only=posting_uid, whole=True)
