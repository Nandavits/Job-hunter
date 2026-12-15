"""Job collectors. Each returns a list of normalised `Job` objects."""
from __future__ import annotations

import re
import time
from typing import Callable

from bs4 import BeautifulSoup

from ..models import Job, html_to_text
from . import amazon, arbeitnow, arbeitsagentur, ats, databerlin, email_alerts, englishjobs, feeds, keyed
from .base import get, log, make_session

PAGE_SOURCES = {"personio", "greenhouse", "lever", "ashby", "workable"}   # Workday/SmartRecruiters read details themselves
SEARCHED_BOARDS = {"smartrecruiters", "workday", "successfactors"}   # searched by word, not read in full


def description_from_page(html: str) -> str:
    """Extract a job description from a public job page (used when a feed has none)."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "header", "footer", "nav", "form"]):
        tag.decompose()
    blocks = soup.select('[class*="jobDescription"], [class*="job-description"], [class*="description"]')
    texts = []
    for block in blocks or [soup.body or soup]:
        text = re.sub(r"\s+", " ", block.get_text(" ", strip=True))
        if len(text) > 40 and not any(text in t or t in text for t in texts):
            texts.append(text)
    return "\n".join(texts)[:20000]


LINKEDIN_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d{6,})", re.I)


# Links sites ask robots not to follow (englishjobs.de/clickout): only opened when YOU ask in the dashboard.
NO_AUTO_READ = re.compile(r"englishjobs\.de/(clickout|subredirect|clickredirect)|jooble\.org/(desc|away)|"
                         r"adzuna\.\w+/(land|details)", re.I)   # robots.txt forbids (Adzuna: not confirmed, so no)
WORKDAY_JOB = re.compile(r"https://(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)(/job/.+)")


def workday_description(session, url: str) -> str:
    """A Workday job's full ad from the careers site's own job API (what its job page loads)."""
    m = WORKDAY_JOB.match(url or "")
    if not m:
        return ""
    host, tenant, site, path = m.groups()
    resp = get(session, f"https://{host}/wday/cxs/{tenant}/{site}{path}")
    if resp is None:
        return ""
    try:
        return html_to_text((resp.json().get("jobPostingInfo") or {}).get("jobDescription") or "")
    except ValueError:
        return ""


def description_for(session, url: str, by_you: bool = False) -> str:
    """Read the full ad text from a job's public page. LinkedIn: its public (logged-out) job view.
    by_you=True: you asked for it (dashboard button); otherwise sites that forbid automatic reading are skipped."""
    if not by_you and NO_AUTO_READ.search(url or ""):
        return ""
    m = LINKEDIN_JOB.search(url or "")
    if m:
        time.sleep(1.5)                                    # be gentle: a few pages per run only
        resp = get(session, f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}",
                   headers={"Accept": "text/html"})
        if resp is None:
            log.info("LinkedIn ad %s: page not available", m.group(1))
            return ""
        soup = BeautifulSoup(resp.text, "lxml")
        block = soup.select_one(".show-more-less-html__markup, .description__text, [class*='description']")
        return re.sub(r"\s+", " ", block.get_text(" ", strip=True))[:20000] if block else ""
    if not url:
        return ""
    resp = get(session, url, headers={"Accept": "text/html"})
    return description_from_page(resp.text) if resp is not None else ""


def fill_missing_descriptions(session, jobs: list[Job], limit: int = 40, short: int = 100) -> None:
    """Some feeds (company boards, job-alert emails) have no ad text; read the job page instead."""
    for job in [j for j in jobs if (j.source in PAGE_SOURCES or j.source in ("email", "berlinstartupjobs"))
                and len(j.description) < short and "glassdoor." not in j.url][:limit]:   # Glassdoor blocks reading
        try:
            text = description_for(session, job.url)
        except Exception as exc:
            log.debug("No description for %s: %s", job.url, exc)
            continue
        if len(text) > len(job.description):
            job.description = text


_local = __import__("threading").local()
LAST_STATS: dict = {}    # the last round's careers sites: {"boards": {"read", "failed", "jobs", "by_ats"}}


def _thread_session(main):
    """The caller's session in the main thread (tests pass fakes); a fresh one per board thread."""
    import threading
    if threading.current_thread() is threading.main_thread() or not isinstance(main, __import__("requests").Session):
        return main
    if getattr(_local, "session", None) is None:
        _local.session = make_session()
    return _local.session


def collect_all(settings, keep: Callable[[Job], bool] | None = None, session=None) -> list[Job]:
    """Run every enabled source. `keep` is a cheap title/location pre-filter."""
    session = session or make_session()
    sources = settings.sources
    jobs: list[Job] = []

    from .. import discovery
    configured = list(sources.get("companies") or [])
    found_ones = [c for c in discovery.due() if (sources.get("discover_companies", True))]
    big = []
    if sources.get("big_companies", True):
        from .. import bigcompanies
        mine = {(c.get("ats"), str(c.get("slug") or c.get("host") or "").lower()) for c in configured}
        try:
            listed = bigcompanies.boards(session)
        except Exception as exc:
            log.warning("Testing big-company careers sites failed: %s", exc)
            listed = list(bigcompanies.BIG)
        big = [dict(c) for c in listed if (c["ats"], c["slug"].lower()) not in mine]
    # big-company boards hold thousands of jobs: search them with your own job titles
    words = list((sources.get("arbeitsagentur") or {}).get("queries") or [])[:8] or ["data"]
    if (getattr(settings, "search", None) or {}).get("graduate_roles"):
        words += [w for w in ("graduate", "trainee") if w not in words]
    from .. import region as regions
    where = regions.region(getattr(settings, "config", {}) or {})
    if where == "india":                         # India: the users' own job titles, boards filtered to India
        internships_only = bool((getattr(settings, "search", None) or {}).get("internships_only"))
        words = list(sources.get("queries") or (regions.INDIA_QUERIES if internships_only else words))
        big = big + [dict(c) for c in regions.INDIA_BOARDS
                     if (c["ats"], c["slug"].lower()) not in {(b["ats"], b["slug"].lower()) for b in big}]
    title_ok = None
    search = getattr(settings, "search", None) or {}
    if callable(search.get("_title_ok")):        # several users searched together: wanted by at least one
        title_ok = search["_title_ok"]
    elif search.get("title_keywords") or search.get("exclude_title_keywords"):
        from ..filters import title_matches
        title_ok = lambda job: not title_matches(job, search)          # noqa: E731
    taken = {(c.get("ats"), str(c.get("slug") or "").lower()) for c in big}
    found_ones = [c for c in found_ones if (c.get("ats"), str(c.get("slug") or "").lower()) not in taken]
    discovered = {id(c) for c in found_ones}
    internships = bool((getattr(settings, "search", None) or {}).get("internships_only"))

    def read_board(company: dict):
        """One company's careers site (runs in a thread: each thread has its own connection)."""
        board = regions.board_for_region(company, where, internships)
        if company.get("ats") in SEARCHED_BOARDS and not company.get("queries"):
            board = {**board, "queries": words}
        if title_ok:                             # skip roles you would not apply to BEFORE opening their pages
            board = {**board, "_title_ok": title_ok}
        own = _thread_session(session)
        found = ats.fetch_company(own, board)
        if keep:
            fill_missing_descriptions(own, [j for j in found if keep(j)])
        return found

    # Careers sites are different servers: read several at once (each one still politely, one page at a time).
    workers = max(1, int(sources.get("parallel_boards", 6)))
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="board") as pool:
        companies = configured + big + found_ones
        if sources.get("skip_searched_boards"):  # big searched sites (Workday, SuccessFactors, ...): not this run
            companies = [c for c in companies if str(c.get("ats") or "").lower() not in SEARCHED_BOARDS]
        futures = [(c, pool.submit(read_board, c)) for c in companies]
        stats = {"read": 0, "failed": 0, "jobs": 0, "by_ats": {}, "errors": []}
        for company, fut in futures:            # results in the usual order; discovery file written here only
            try:
                found = fut.result()
                stats["read"] += 1
                stats["jobs"] += len(found)
                kind = company.get("ats") or "?"
                stats["by_ats"][kind] = stats["by_ats"].get(kind, 0) + 1
            except Exception as exc:  # one broken board must not stop the run
                stats["failed"] += 1
                if len(stats["errors"]) < 15:
                    stats["errors"].append(f"{company.get('name')}: {type(exc).__name__}: {exc}"[:200])
                log.warning("Failed %s: %s", company.get("name"), exc)
                if id(company) in discovered:
                    discovery.mark(company, None)
                continue
            if id(company) in discovered:
                discovery.mark(company, len(found))
            log.info("%-20s %3d jobs", company.get("name", "?"), len(found))
            jobs.extend(found)
        LAST_STATS.setdefault("boards", {})[where or "germany"] = stats

    an = sources.get("arbeitnow") or {}
    if an.get("enabled"):
        try:
            found = arbeitnow.fetch(session, an)
            if keep:
                fill_missing_descriptions(session, [j for j in found if keep(j)])
            jobs.extend(found)
        except Exception as exc:
            log.warning("Arbeitnow failed: %s", exc)

    ej = sources.get("englishjobs") or {}
    if ej.get("enabled", True):
        try:
            jobs.extend(englishjobs.fetch(session, ej, list(ej.get("queries") or words)))
        except Exception as exc:
            log.warning("englishjobs.de failed: %s", exc)

    amz = sources.get("amazon") or {}
    if amz.get("enabled"):
        try:
            jobs.extend(amazon.fetch(session, amz))
        except Exception as exc:
            log.warning("Amazon failed: %s", exc)

    dbn = sources.get("databerlin") or {}
    if dbn.get("enabled"):
        try:
            jobs.extend(databerlin.fetch(session, dbn, keep=keep))
        except Exception as exc:
            log.warning("Data Berlin failed: %s", exc)

    ba = sources.get("arbeitsagentur") or {}
    if ba.get("enabled"):
        try:
            found = arbeitsagentur.fetch(session, ba, keep=keep)
            log.info("%-20s %3d jobs", "Arbeitsagentur", len(found))
            jobs.extend(found)
        except Exception as exc:
            log.warning("Arbeitsagentur failed: %s", exc)

    fd = sources.get("feeds") or {}
    if fd.get("enabled", True) and where != "india":      # one read per round (the feeds hold both countries)
        try:
            found = feeds.fetch_all(session, fd, words)
            if keep:
                found = [j for j in found if keep(j)]
                fill_missing_descriptions(session, [j for j in found if j.source == "berlinstartupjobs"],
                                          limit=25, short=200)
            jobs.extend(found)
        except Exception as exc:
            log.warning("Job feeds failed: %s", exc)

    keys = sources.get("api_keys") or {}
    if keys:                                     # Adzuna / Jooble with the keys from the Admin page
        try:
            found = keyed.fetch_all(session, keys, words, where or "germany")
            jobs.extend([j for j in found if keep is None or keep(j)])
        except Exception as exc:
            log.warning("Keyed job APIs failed: %s", exc)

    mail = sources.get("email_alerts") or {}
    if mail.get("enabled"):
        try:
            found = []
            for address, password in settings.mail_accounts() or [("", "")]:   # every Gmail account in .env
                try:
                    found.extend(email_alerts.fetch(mail, address, password))
                except Exception as exc:
                    log.warning("Email alerts of %s failed: %s", address, exc)
            if keep:
                fill_missing_descriptions(session, [j for j in found if keep(j)])
            jobs.extend(found)
        except Exception as exc:
            log.warning("Email alerts failed: %s", exc)

    if ((getattr(settings, "config", None) or {}).get("social") or {}).get("enabled"):
        try:                                     # jobs from LinkedIn hiring posts (read by the social reader)
            from ..posts import recent_jobs
            found = recent_jobs()
            log.info("%-20s %3d jobs", "LinkedIn posts", len(found))
            jobs.extend(found)
        except Exception as exc:
            log.warning("Jobs from LinkedIn posts failed: %s", exc)

    if sources.get("discover_companies", True):
        discovery.learn(jobs, configured)          # companies linked from these ads: checked from now on
        # companies with matching ads whose careers page no ad links to: look it up by name
        names = [j.company for j in jobs if j.source not in ats.FETCHERS and (keep is None or keep(j))]
        try:
            discovery.probe(session, names, configured)
        except Exception as exc:
            log.warning("Looking up careers pages failed: %s", exc)
        # companies watched directly (Berlin start-ups, data-tool companies, Indian start-ups): a few per round
        if sources.get("target_companies", True):
            from .. import targets
            try:
                discovery.probe(session, targets.names(), configured, limit=targets.PER_RUN,
                                places=targets.INDIA_OR_GERMANY)
            except Exception as exc:
                log.warning("Looking up the watched companies failed: %s", exc)
        # every company hiring IT/data people in Germany (job agency, once a day): look up their pages too
        if sources.get("all_it_employers", True):
            from .. import employers
            try:
                employers.harvest(session)
                discovery.probe(session, employers.names(), configured, limit=employers.PER_RUN)
            except Exception as exc:
                log.warning("Looking up IT employers failed: %s", exc)
    return jobs
