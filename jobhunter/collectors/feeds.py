"""Free public job feeds and APIs (official, no key, robots allow them). Each keeps the site's own job link,
so the dashboard credits and links back to the source, as these sites ask.

  berlinstartupjobs  Berlin Startup Jobs RSS (berlinstartupjobs.com/feed/ and its category feeds)
  jobicy             Jobicy remote-jobs API, Germany/Europe, data & analytics
  himalayas          Himalayas job search API, jobs open to people in Germany / India
  remoteok           Remote OK API (asks API users to credit and link to Remote OK)
  workingnomads      Working Nomads exposed-jobs API
  hn                 Hacker News "Who is hiring?" (this month's thread, via the official Algolia HN API)

Every feed is asked at most every few hours (FEEDS: min_hours), the last time kept in data/feeds-state.json,
and one feed failing never stops the others.
"""
from __future__ import annotations

import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ..models import Job, html_to_text
from .base import get, log

STATE_FILE = None        # default data/feeds-state.json (tests point it elsewhere)


def _iso(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="seconds")
    text = str(value).strip()
    try:
        return parsedate_to_datetime(text).astimezone(timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return text[:25]


# --------------------------------------------------------------------------- Berlin Startup Jobs (RSS)
BSJ_FEEDS = ["https://berlinstartupjobs.com/feed/", "https://berlinstartupjobs.com/engineering/feed/"]


def parse_bsj(xml: bytes) -> list[Job]:
    jobs = []
    root = ET.fromstring(xml)
    for item in root.iter("item"):
        title = html.unescape(item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link:
            continue
        role, _, company = title.rpartition(" // ")             # "Data Analyst (m/f/d) // Company"
        jobs.append(Job(source="berlinstartupjobs", external_id=link.rstrip("/").split("/")[-1],
                        company=(company or "").strip(), title=(role or title).strip(), url=link,
                        location="Berlin, Germany", description=html_to_text(item.findtext("description") or ""),
                        posted_at=_iso(item.findtext("pubDate")), extra={"short_ad": True}))
    return jobs


def fetch_bsj(session) -> list[Job]:
    found: dict[str, Job] = {}
    for url in BSJ_FEEDS:
        resp = get(session, url, headers={"Accept": "application/rss+xml, application/xml"})
        if resp is not None:
            for job in parse_bsj(resp.content):
                found.setdefault(job.external_id, job)
    return list(found.values())


# --------------------------------------------------------------------------- Jobicy
def parse_jobicy(data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs") or []:
        if not j.get("url") or not j.get("jobTitle"):
            continue
        jobs.append(Job(source="jobicy", external_id=str(j.get("id") or j["url"]), company=j.get("companyName") or "",
                        title=html.unescape(j["jobTitle"]), url=j["url"],
                        location=f"Remote ({j.get('jobGeo') or 'anywhere'})", remote=True,
                        description=html_to_text(j.get("jobDescription") or j.get("jobExcerpt") or ""),
                        posted_at=_iso(j.get("pubDate")), extra={"level": j.get("jobLevel") or ""}))
    return jobs


def fetch_jobicy(session) -> list[Job]:
    found: dict[str, Job] = {}
    for geo in ("germany", "europe"):
        resp = get(session, "https://jobicy.com/api/v2/remote-jobs",
                   params={"count": 50, "geo": geo, "industry": "data-science"})
        if resp is not None:
            for job in parse_jobicy(resp.json()):
                found.setdefault(job.external_id, job)
    return list(found.values())


# --------------------------------------------------------------------------- Himalayas
def parse_himalayas(data: dict, place: str) -> list[Job]:
    jobs = []
    for j in data.get("jobs") or []:
        link = j.get("guid") or j.get("applicationLink") or ""
        if not link or not j.get("title"):
            continue
        jobs.append(Job(source="himalayas", external_id=link.rstrip("/").split("/")[-1], company=j.get("companyName") or "",
                        title=j["title"], url=link, location=f"Remote ({place})", remote=True,
                        description=html_to_text(j.get("description") or j.get("excerpt") or ""),
                        posted_at=_iso(j.get("pubDate")), extra={"level": ", ".join(j.get("seniority") or [])}))
    return jobs


def fetch_himalayas(session, queries: list[str], countries=("Germany", "India")) -> list[Job]:
    found: dict[str, Job] = {}
    for country in countries:
        for q in queries[:8]:
            resp = get(session, "https://himalayas.app/jobs/api/search",
                       params={"q": q, "country": country, "limit": 20})
            if resp is not None:
                for job in parse_himalayas(resp.json(), country):
                    found.setdefault(job.external_id, job)
            time.sleep(1)
    return list(found.values())


# --------------------------------------------------------------------------- Remote OK
DATA_TAGS = {"data", "analytics", "analyst", "sql", "python", "machine learning", "ai", "bi", "data science",
             "data engineer", "statistics"}


def parse_remoteok(items: list) -> list[Job]:
    jobs = []
    for j in items or []:
        if not isinstance(j, dict) or not j.get("position") or not j.get("url"):
            continue                                            # the first item is Remote OK's legal notice
        tags = {str(t).lower() for t in j.get("tags") or []}
        if not (tags & DATA_TAGS) and not re.search(r"data|analy|\bbi\b|machine learning|\bai\b", j["position"], re.I):
            continue
        jobs.append(Job(source="remoteok", external_id=str(j.get("id") or j["url"]), company=j.get("company") or "",
                        title=j["position"], url=j["url"], location=f"Remote ({j.get('location') or 'anywhere'})",
                        remote=True, description=html_to_text(j.get("description") or ""),
                        posted_at=_iso(j.get("date") or j.get("epoch"))))
    return jobs


def fetch_remoteok(session) -> list[Job]:
    resp = get(session, "https://remoteok.com/api")
    return parse_remoteok(resp.json()) if resp is not None else []


# --------------------------------------------------------------------------- Working Nomads
def parse_workingnomads(items: list) -> list[Job]:
    jobs = []
    for j in items or []:
        if not j.get("url") or not j.get("title"):
            continue
        if not re.search(r"data|analy|\bbi\b|machine learning|\bai\b", f"{j['title']} {j.get('category_name', '')}", re.I):
            continue
        jobs.append(Job(source="workingnomads", external_id=j["url"].rstrip("/").split("/")[-1],
                        company=j.get("company_name") or "", title=j["title"], url=j["url"],
                        location=f"Remote ({j.get('location') or 'anywhere'})", remote=True,
                        description=html_to_text(j.get("description") or ""), posted_at=_iso(j.get("pub_date"))))
    return jobs


def fetch_workingnomads(session) -> list[Job]:
    resp = get(session, "https://www.workingnomads.com/api/exposed_jobs/")
    return parse_workingnomads(resp.json()) if resp is not None else []


# --------------------------------------------------------------------------- Hacker News "Who is hiring?"
HN_PLACES = re.compile(r"berlin|germany|munich|m[uü]nchen|hamburg|frankfurt|cologne|k[oö]ln|europe|\bemea\b|"
                       r"bangalore|bengaluru|hyderabad|chennai|india", re.I)


def parse_hn(hits: list) -> list[Job]:
    jobs = []
    for h in hits or []:
        text = html_to_text(h.get("comment_text") or "")
        if not text or not re.search(r"data|analy|\bbi\b|machine learning", text, re.I):
            continue
        first = text.strip().split("\n")[0]
        parts = [p.strip() for p in first.split("|")]
        if len(parts) < 3 or not HN_PLACES.search(first):       # "Company | Role | Location | ..."
            continue
        place = next((p for p in parts[1:] if HN_PLACES.search(p)), parts[2])
        role = next((p for p in parts[1:] if re.search(r"data|analy|engineer|scien|developer|\bbi\b", p, re.I)), parts[1])
        link = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        jobs.append(Job(source="hn", external_id=str(h.get("objectID")), company=parts[0][:120], title=role[:200],
                        url=link, location=place[:120], remote="remote" in first.lower(), description=text,
                        posted_at=_iso(h.get("created_at"))))
    return jobs


def fetch_hn(session) -> list[Job]:
    resp = get(session, "https://hn.algolia.com/api/v1/search_by_date",
               params={"tags": "story,author_whoishiring", "hitsPerPage": 5})
    if resp is None:
        return []
    story = next((s for s in resp.json().get("hits") or [] if "who is hiring" in (s.get("title") or "").lower()), None)
    if not story:
        return []
    jobs: list[Job] = []
    for page in range(5):
        r = get(session, "https://hn.algolia.com/api/v1/search",
                params={"tags": f"comment,story_{story['objectID']}", "hitsPerPage": 200, "page": page})
        if r is None:
            break
        data = r.json()
        jobs += parse_hn([h for h in data.get("hits") or [] if str(h.get("parent_id")) == str(story["objectID"])])
        if page + 1 >= int(data.get("nbPages") or 0):
            break
    return jobs


# --------------------------------------------------------------------------- running them politely
FEEDS = {                         # name: (function, min hours between two reads)
    "berlinstartupjobs": (lambda s, q: fetch_bsj(s), 0.5),
    "jobicy": (lambda s, q: fetch_jobicy(s), 2),
    "himalayas": (lambda s, q: fetch_himalayas(s, q), 2),
    "remoteok": (lambda s, q: fetch_remoteok(s), 2),
    "workingnomads": (lambda s, q: fetch_workingnomads(s), 2),
    "hn": (lambda s, q: fetch_hn(s), 6),
}


def _state_path() -> Path:
    if STATE_FILE:
        return Path(STATE_FILE)
    from ..config import DATA_DIR
    return DATA_DIR / "feeds-state.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        _state_path().parent.mkdir(parents=True, exist_ok=True)
        _state_path().write_text(json.dumps(state, indent=1), encoding="utf-8")
    except OSError as exc:
        log.warning("Could not save the feed state: %s", exc)


def fetch_all(session, cfg: dict, queries: list[str]) -> list[Job]:
    """Every feed that is switched on (default: all) and due. The status of each read is kept for the admin
    page: {name: {"at", "jobs", "error"}}."""
    state = _load_state()
    jobs: list[Job] = []
    for name, (fn, hours) in FEEDS.items():
        if (cfg.get(name) or {}).get("enabled", True) is False:
            continue
        last = state.get(name) or {}
        if time.time() - float(last.get("at") or 0) < hours * 3600:
            continue
        try:
            found = fn(session, queries or ["data analyst"])
            state[name] = {"at": time.time(), "jobs": len(found), "error": ""}
            jobs += found
            log.info("%-20s %3d jobs", name, len(found))
        except Exception as exc:                                 # one feed never stops the others
            state[name] = {"at": time.time(), "jobs": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}
            log.warning("Feed %s failed: %s", name, exc)
    _save_state(state)
    return jobs


def status() -> dict:
    return _load_state()
