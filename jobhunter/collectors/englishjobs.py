"""English Jobs Germany (englishjobs.de): English-speaking jobs in Germany, gathered from many job sites.

Read politely: only the public search-result pages (newest first), one or two pages per search word.
englishjobs.de asks robots not to follow its /clickout/ links to the original ads, so Job Hunter does not:
each job keeps the short summary from the result page, is marked as a short ad, and you open the full
ad yourself from the dashboard. When the same job also comes from a source with the full ad text
(job agency, a company's careers site ...), that copy is used instead.
"""
from __future__ import annotations

import datetime as dt
import re
import time

from bs4 import BeautifulSoup

from .base import get, log
from ..models import Job

BASE = "https://englishjobs.de"
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


BADGES = re.compile(r"^(apply now!?|jetzt bewerben!?|easy apply|quick apply|featured|sponsored|top job|new|neu|"
                    r"hot|urgent|promoted)$", re.I)


def _slug(query: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")


def _date(text: str, today: dt.date | None = None) -> str:
    """'November 27' -> 2026-11-27 (last year if that date is still ahead); 'today'/'yesterday'/'3 days ago'."""
    today = today or dt.date.today()
    t = (text or "").strip().lower()
    if t == "today":
        return today.isoformat()
    if t == "yesterday":
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.match(r"(\d+)\s+days?\s+ago", t)
    if m:
        return (today - dt.timedelta(days=int(m.group(1)))).isoformat()
    m = re.match(r"([a-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?$", t)
    if m and m.group(1) in MONTHS:
        year = int(m.group(3) or today.year)
        try:
            day = dt.date(year, MONTHS[m.group(1)], int(m.group(2)))
        except ValueError:
            return ""
        if not m.group(3) and day > today:
            day = day.replace(year=year - 1)
        return day.isoformat()
    return ""


def parse(html, today: dt.date | None = None) -> list[Job]:
    soup = BeautifulSoup(html, "lxml")
    jobs = []
    for card in soup.select("div.js-job"):
        link = card.select_one("a.js-joblink")
        title = card.select_one("h3")
        if not link or not title:
            continue
        facts = [li.get_text(" ", strip=True) for li in card.select("ul li")]
        facts = [f for f in facts if f and not BADGES.match(f)]          # "Apply now!", "Featured" ...
        remote = any("remote" in f.lower() for f in facts)
        posted = next((f for f in facts if _date(f, today)), "")
        rest = [f for f in facts if f != posted and "remote" not in f.lower()]
        company, location = (rest + ["", ""])[:2]
        summary = ""
        for el in card.find_all(["p", "div"]):
            text = el.get_text(" ", strip=True)
            if not el.find(["ul", "h3", "a"]) and len(text) > len(summary) and text not in facts:
                summary = text
        jid = card.get("id") or link["href"].rstrip("/").split("/")[-1]
        jobs.append(Job(
            source="englishjobs", external_id=jid, company=company, title=title.get_text(" ", strip=True),
            url=BASE + link["href"].split("?")[0] if link["href"].startswith("/") else link["href"],
            location=f"{location}, Germany" if location and "germany" not in location.lower() else location,
            description="",                                   # the full ad is on another site (see above)
            posted_at=_date(posted, today), remote=remote,
            extra={"short_ad": True, "summary": summary[:600]},
        ))
    return jobs


def fetch(session, cfg: dict, queries: list[str]) -> list[Job]:
    found: dict[str, Job] = {}
    for query in queries:
        for page in range(1, int(cfg.get("pages", 2)) + 1):
            params = {"sort": "date"}
            if page > 1:
                params["page"] = page
            resp = get(session, f"{BASE}/jobs/{_slug(query)}", params=params)
            if resp is None:
                break
            jobs = parse(resp.content)
            for job in jobs:
                found.setdefault(job.external_id, job)
            if len(jobs) < 20:
                break
            time.sleep(float(cfg.get("pause_seconds", 1.5)))     # polite
    log.info("%-20s %3d jobs", "englishjobs.de", len(found))
    return list(found.values())
