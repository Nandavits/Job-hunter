"""Job search APIs that need a free key (the admin pastes it on the Admin page; it is stored encrypted).

  adzuna   Adzuna job search API (developer.adzuna.com): app_id + app_key; Germany = "de", India = "in"
  jooble   Jooble REST API (jooble.org/api/about): one key, POST https://jooble.org/api/<key>

Both aggregate many job sites. Each is asked at most every few hours (state kept with the feeds), with a few
search words, newest first, so the free limits are never reached.
Careerjet is not used: its API must be called on behalf of a person (their IP address and browser), which a
background search is not.
"""
from __future__ import annotations

import time

from ..models import Job, html_to_text
from .base import get, log

ADZUNA_COUNTRY = {"germany": "de", "india": "in"}
EVERY_HOURS = 6      # per country: ~48 calls a day for both countries, ~1,450 a month per site
MAX_WORDS = 6        # the first words of every user, taken in turn (see multiuser.collect.merged_settings)
JOOBLE_PLACE = {"germany": "Germany", "india": "India"}


def parse_adzuna(data: dict) -> list[Job]:
    jobs = []
    for j in data.get("results") or []:
        if not j.get("redirect_url") or not j.get("title"):
            continue
        jobs.append(Job(source="adzuna", external_id=str(j.get("id") or j["redirect_url"]),
                        company=(j.get("company") or {}).get("display_name") or "",
                        title=html_to_text(j["title"]), url=j["redirect_url"],
                        location=(j.get("location") or {}).get("display_name") or "",
                        description=html_to_text(j.get("description") or ""), posted_at=j.get("created") or "",
                        extra={"short_ad": True}))
    return jobs


def fetch_adzuna(session, app_id: str, app_key: str, queries: list[str], region: str = "germany",
                 pause: float = 1.0) -> list[Job]:
    country = ADZUNA_COUNTRY.get(region, "de")
    found: dict[str, Job] = {}
    for q in queries[:MAX_WORDS]:
        resp = get(session, f"https://api.adzuna.com/v1/api/jobs/{country}/search/1",
                   params={"app_id": app_id, "app_key": app_key, "what": q, "results_per_page": 50,
                           "sort_by": "date", "max_days_old": 3, "content-type": "application/json"})
        if resp is not None:
            for job in parse_adzuna(resp.json()):
                found.setdefault(job.external_id, job)
        time.sleep(pause)
    return list(found.values())


def parse_jooble(data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs") or []:
        if not j.get("link") or not j.get("title"):
            continue
        jobs.append(Job(source="jooble", external_id=str(j.get("id") or j["link"]), company=j.get("company") or "",
                        title=html_to_text(j["title"]), url=j["link"], location=j.get("location") or "",
                        description=html_to_text(j.get("snippet") or ""), posted_at=(j.get("updated") or "")[:19],
                        extra={"short_ad": True, "via": j.get("source") or ""}))
    return jobs


def fetch_jooble(session, key: str, queries: list[str], region: str = "germany", pause: float = 1.0) -> list[Job]:
    found: dict[str, Job] = {}
    for q in queries[:MAX_WORDS]:
        try:
            resp = session.post(f"https://jooble.org/api/{key}", timeout=20,
                                json={"keywords": q, "location": JOOBLE_PLACE.get(region, "Germany"), "page": 1})
        except Exception as exc:
            log.warning("Jooble failed: %s", exc)
            break
        if resp.status_code != 200:
            log.warning("Jooble answered HTTP %s", resp.status_code)
            break
        for job in parse_jooble(resp.json()):
            found.setdefault(job.external_id, job)
        time.sleep(pause)
    return list(found.values())


def fetch_all(session, keys: dict, queries: list[str], region: str) -> list[Job]:
    """Every keyed API that has a key and is due (every 3 hours per country); status kept with the feeds."""
    from . import feeds
    state = feeds._load_state()
    jobs: list[Job] = []
    plans = []
    if keys.get("adzuna_id") and keys.get("adzuna_key"):
        plans.append(("adzuna", lambda: fetch_adzuna(session, keys["adzuna_id"], keys["adzuna_key"], queries, region)))
    if keys.get("jooble"):
        plans.append(("jooble", lambda: fetch_jooble(session, keys["jooble"], queries, region)))
    for name, fn in plans:
        slot = f"{name}:{region}"
        if time.time() - float((state.get(slot) or {}).get("at") or 0) < EVERY_HOURS * 3600:
            continue
        try:
            found = fn()
            state[slot] = {"at": time.time(), "jobs": len(found), "error": ""}
            jobs += found
            log.info("%-20s %3d jobs", slot, len(found))
        except Exception as exc:
            state[slot] = {"at": time.time(), "jobs": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}
            log.warning("%s failed: %s", slot, exc)
    feeds._save_state(state)
    return jobs
