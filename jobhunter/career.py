"""Find the company's own application page for jobs seen on LinkedIn / StepStone / XING / Indeed.

Applying on the employer's careers site means no automation ever touches your job-board accounts.
Four ways, cheapest first:
  1. LinkedIn's public job view often names the employer's own "Apply" link.
  2. The company's job board, if Job Hunter already knows it (data/discovered-companies.json, config.yaml).
  3. The Bundesagentur job search (public API): its listing of the same job often has the employer's link.
  4. The company's board on Greenhouse, Lever, Ashby, Personio, SmartRecruiters or Teamtailor, with the
     slug guessed from the company name.
  5. The company's own website (www.<name>.de / .com): its careers page, the job system behind it, the job.
A link is used only if it is the employer's own page for THIS job: same company and same title, not a job
board, not just a homepage.
Only public, logged-out pages are read, a few per run.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup

from .collectors import LINKEDIN_JOB, ats
from .collectors.base import get
from .collectors.base import log as _base_log
from .dedupe import normalize_company, same_title

log = logging.getLogger("jobhunter")
base_log_name = _base_log.name

JOB_BOARD_HOSTS = ("linkedin.", "stepstone.", "xing.", "indeed.", "glassdoor.", "jobs.ch", "monster.",
                   "englishjobs.", "jobware.", "kimeta.", "jobvector.", "berlinstartupjobs.", "get-in-it.",
                   "absolventa.", "yourfirm.", "jooble.", "stellenanzeigen.", "jobs.de", "arbeitnow.",
                   # India
                   "naukri.", "internshala.", "foundit.", "unstop.", "wellfound.", "angel.co", "instahyre.",
                   "cutshort.", "hirist.", "shine.com", "timesjobs.", "apna.co", "freshersworld.", "monsterindia.")
# Boards whose public job page carries the employer's own "Apply" link (reading the page is allowed).
OFFSITE_LINK_BOARDS = ("arbeitnow.",)
GUESS_SYSTEMS = ("greenhouse", "lever", "ashby", "personio", "smartrecruiters", "teamtailor")
NOT_FOUND_NOTE = "no company careers link found"


def is_job_board(url: str) -> bool:
    host = urlparse(url or "").netloc.lower()
    return any(h in host for h in JOB_BOARD_HOSTS)


def linkedin_offsite_link(html: str) -> str:
    """The employer's own apply link on a LinkedIn public job page, if it has one."""
    soup = BeautifulSoup(html, "lxml")
    candidates = []
    code = soup.select_one("code#applyUrl")
    if code:
        candidates.append(code.decode_contents())
    candidates += [a.get("href", "") for a in soup.select("a[href*='externalApply'], a[data-tracking-control-name*='offsite']")]
    for raw in candidates:
        m = re.search(r"https?://[^\s\"'<>]+", raw.replace("&amp;", "&"))
        if not m:
            continue
        link = m.group(0)
        target = parse_qs(urlparse(link).query).get("url")
        link = unquote(target[0]) if target else link
        if link.startswith("http") and not is_job_board(link):
            return link
    return ""


def slug_guesses(company: str) -> list[str]:
    """'CKM Group GmbH' -> ['ckmgroup', 'ckm-group', 'ckm']."""
    legal = {"gmbh", "ag", "se", "kg", "co", "ug", "mbh", "inc", "ltd", "llc", "bv", "sa", "kgaa", "ohg", "ev"}
    words = [w for w in re.findall(r"[a-z0-9]+", (company or "").lower().replace("ä", "ae")
                                    .replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")) if w not in legal]
    if not words:
        return []
    short = re.findall(r"[a-z0-9]+", normalize_company(company))
    guesses = ["".join(words), "-".join(words), "".join(short), words[0]]
    return [g for g in dict.fromkeys(guesses) if len(g) >= 3]


def find_on_company_boards(session, company: str, title: str) -> tuple[str, str]:
    """(application link, ad text) of the same job on the company's own job board, if found."""
    quiet = logging.getLogger(base_log_name)
    level = quiet.level
    quiet.setLevel(logging.ERROR)            # most guesses do not exist; that is expected, not a warning
    try:
        return _search_boards(session, company, title)
    finally:
        quiet.setLevel(level)


def clean_company(name: str) -> str:
    """Indeed and others add the city: 'Allianz - Frankfurt am Main' -> 'Allianz'."""
    return re.sub(r"\s+[-–|]\s+[^-–|]+$", "", (name or "").strip()) or (name or "").strip()


# The job agency refuses (403) after many lookups in a row: a few per run, and none after a refusal.
AGENCY_LIMIT = 15
_agency = {"used": 0, "blocked": False, "cache": {}}


def agency_search(session, title: str):
    """Job agency search for a title: list of jobs, or None when refused / down (then not asked again this run)."""
    from .collectors import arbeitsagentur as ba
    if time.time() - _agency.setdefault("since", time.time()) > 3600:   # the dashboard runs for days: fresh each hour
        _agency.update(used=0, blocked=False, cache={}, since=time.time())
    if title in _agency["cache"]:
        return _agency["cache"][title]
    if _agency["blocked"] or _agency["used"] >= AGENCY_LIMIT:
        return None
    _agency["used"] += 1
    try:
        resp = ba.get(session, f"{ba.BASE}{ba.SEARCH_PATHS[0]}", params={"was": title, "size": 100}, headers=ba.HEADERS)
        if resp is not None and resp.status_code == 200:
            _agency["cache"][title] = ba.parse_search(resp.json())
            return _agency["cache"][title]
    except Exception:
        pass
    _agency["blocked"] = True
    return None


def good_link(link: str) -> bool:
    """The employer's own page for a job: a web link, not a job board, not just a homepage or job list."""
    from .autofill import is_homepage
    return bool(link) and link.startswith("http") and not is_job_board(link) and not is_homepage(link) \
        and "arbeitsagentur.de" not in link


def _known_boards() -> list[dict]:
    """Company boards Job Hunter knows: found earlier (discovery) and the big companies (BMW, Siemens, ...)."""
    from .discovery import companies
    entries = [e for e in companies().values() if e.get("ats") and e.get("name")]
    try:
        from .bigcompanies import boards
        entries += [b for b in boards(check=False) if b.get("ats") and b.get("name")]
    except Exception:
        pass
    return entries


def from_known_boards(session, company: str, title: str) -> tuple[str, str]:
    """The same job on a company board Job Hunter already knows (found earlier, big companies, config.yaml)."""
    from .dedupe import same_company
    for entry in _known_boards():                 # strict name match: "Acme Data" is not "Data Solutions"
        if not same_company(company, entry["name"]):
            continue
        try:
            jobs = ats.fetch_company(session, entry)
        except Exception:
            continue
        for job in jobs:
            link = job.apply_url or job.url
            if same_title(job.title, title) and good_link(link):
                return link, job.description
    return "", ""


def from_job_agency(session, company: str, title: str) -> tuple[str, str]:
    """The Bundesagentur listing of the same job: its link to the employer's own application page.
    (Searching by employer name returns nothing, so search the title and match the company here.)"""
    from .collectors import arbeitsagentur as ba
    from .dedupe import same_job
    if not company or not title:
        return "", ""
    for found in (agency_search(session, title),):
        for hit in found or []:
            if not same_job(company, title, hit.company, hit.title):
                continue
            link, text = hit.apply_url, ""
            try:
                detail = ba.fetch_detail(session, hit.external_id)
                text = ba.parse_detail(detail)
                link = link or ba._specific(detail.get("allianzpartnerUrl") or detail.get("externeUrl") or "")
            except Exception:
                pass
            if good_link(link):
                return link, text
    return "", ""


CAREER_PATHS = ("/karriere", "/careers", "/jobs", "/de/karriere", "/en/careers", "/career", "/stellenangebote", "")
SITE_TLDS = (".de", ".com")
INDIA_TLDS = (".com", ".in", ".co.in")     # Indian companies: tcs.com, zoho.in, xyz.co.in
WEBSITE_REQUESTS = 14                      # per job: a few guesses, never a crawl


def company_websites(company: str, tlds: tuple = SITE_TLDS) -> list[str]:
    """'CKM Group GmbH' -> ['https://www.ckmgroup.de', 'https://www.ckmgroup.com', 'https://www.ckm-group.de', ...]."""
    out = []
    for guess in slug_guesses(company)[:2]:     # the whole name only: "Next Kraftwerke" is not next.de
        for tld in tlds:
            out.append(f"https://www.{guess}{tld}")
    return list(dict.fromkeys(out))


def _site_is_company(html: str, company: str) -> bool:
    """The page really belongs to this company: every word of its name (3+ letters) appears on it."""
    words = re.findall(r"[a-z0-9äöüß]{3,}", normalize_company(company))
    low = (html or "").lower()
    return bool(words) and all(w in low for w in words)


def from_company_website(session, company: str, title: str, tlds: tuple = SITE_TLDS) -> tuple[str, str]:
    """Go to the company's own website, find its careers page, recognise the job system behind it
    (Personio, Greenhouse, Workday, SuccessFactors, ...) and look for the same job there."""
    from .collectors.ats import FETCHERS, detect_ats
    quiet = logging.getLogger(base_log_name)
    level = quiet.level
    quiet.setLevel(logging.ERROR)              # most guessed addresses do not exist: expected
    requests_left = WEBSITE_REQUESTS
    try:
        for site in company_websites(company, tlds):
            for path in CAREER_PATHS:
                if requests_left <= 0:
                    return "", ""
                requests_left -= 1
                resp = get(session, site + path, headers={"Accept": "text/html"}, retries=0, timeout=8)
                if resp is None:
                    if path == CAREER_PATHS[0]:
                        break                  # the site itself does not answer: next domain
                    continue
                html = resp.text or ""
                if not _site_is_company(html, company):
                    break                      # someone else's site with a similar name
                boards = [b for b in detect_ats(html + " " + resp.url) if b["ats"] in FETCHERS]
                for board in boards:
                    try:
                        jobs = ats.fetch_company(session, {**board, "name": company})
                    except Exception:
                        continue
                    for job in jobs:
                        link = job.apply_url or job.url
                        if same_title(job.title, title) and good_link(link):
                            try:
                                from .discovery import learn
                                learn([{"company": company, "url": link}])     # known next time
                            except Exception:
                                pass
                            return link, job.description
                if boards:
                    return "", ""              # found the company's job system: the job is not on it
    finally:
        quiet.setLevel(level)
    return "", ""


def _search_boards(session, company: str, title: str) -> tuple[str, str]:
    """All guessed boards at once (most guesses do not exist: waiting for each in turn took a minute)."""
    from concurrent.futures import ThreadPoolExecutor
    tries = [(slug, system) for slug in slug_guesses(company) for system in GUESS_SYSTEMS]

    def one(item):
        slug, system = item
        try:
            return ats.fetch_company(session, {"name": company, "ats": system, "slug": slug})
        except Exception:
            return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for jobs in pool.map(one, tries):
            for job in jobs:
                link = job.apply_url or job.url
                if same_title(job.title, title) and good_link(link):
                    return link, job.description
    return "", ""


def offsite_apply_link(html: str, page_url: str) -> str:
    """The "Apply" link on a job board's page that leads to the employer's own site."""
    host = urlparse(page_url).netloc.lower()
    soup = BeautifulSoup(html or "", "lxml")
    for a in soup.find_all("a", href=True):
        text = " ".join(a.get_text(" ", strip=True).split()).lower()
        href = a["href"].strip()
        if not re.search(r"\b(apply|bewerben|bewerbung|application)\b", text + " " + " ".join(a.get("class", []))):
            continue
        target = parse_qs(urlparse(href).query).get("url")
        href = unquote(target[0]) if target else href
        if href.startswith("http") and host not in urlparse(href).netloc.lower() and good_link(href):
            return href
    return ""


def find_career_link(session, job: dict) -> tuple[str, str]:
    """(employer's application link, ad text) for a job seen on a job board."""
    url = job.get("url") or ""
    m = LINKEDIN_JOB.search(url)
    if m:
        time.sleep(1.5)
        resp = get(session, f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}",
                   headers={"Accept": "text/html"})
        if resp is not None:
            link = linkedin_offsite_link(resp.text)
            if good_link(link):
                text = ""
                try:
                    from .collectors import description_for
                    text = description_for(session, link)
                except Exception:
                    pass
                return link, text
    if any(b in urlparse(url).netloc.lower() for b in OFFSITE_LINK_BOARDS):
        resp = get(session, url, headers={"Accept": "text/html"}, retries=1, timeout=15)
        link = offsite_apply_link(resp.text, url) if resp is not None else ""
        if link:
            return link, ""
    company, title = clean_company(job.get("company") or ""), job.get("title") or ""
    from .dedupe import NOT_A_COMPANY
    if not company.strip() or NOT_A_COMPANY.match(company):    # no real company name: no safe match possible
        return "", ""
    from functools import partial
    from .region import in_india
    if in_india(job.get("location") or ""):
        # Indian job: the German job agency has nothing; company sites end in .com / .in / .co.in
        finders = (from_known_boards, find_on_company_boards, partial(from_company_website, tlds=INDIA_TLDS))
    else:
        finders = (from_known_boards, from_job_agency, find_on_company_boards, from_company_website)
    for finder in finders:
        try:
            link, text = finder(session, company, title)
        except Exception as exc:
            log.debug("Company link lookup (%s) failed for %s: %s", getattr(finder, "__name__", "website"), company, exc)
            continue
        if good_link(link):
            return link, text
    return "", ""


def add_career_links(store, session, min_score: int, limit: int = 25) -> int:
    """For good job-board matches without a company link yet, look for the employer's own page."""
    def unscored(r):
        return len(r.get("description") or "") < 100

    rows = [r for r in store.list(limit=100_000)
            if r["status"] in ("new", "prepared") and ((r["score"] or 0) >= min_score or unscored(r))
            and is_job_board(r["url"]) and not (r.get("apply_url") and not is_job_board(r["apply_url"]))
            and NOT_FOUND_NOTE not in (r.get("notes") or "")]
    rows.sort(key=lambda r: (not unscored(r), -(r["score"] or 0)))     # unscored first: they need the ad text
    found = 0
    for row in rows[:limit]:
        try:
            link, text = find_career_link(session, row)
        except Exception as exc:
            log.debug("Career link lookup failed for %s: %s", row["company"], exc)
            continue
        if link:
            update = {"apply_url": link}
            if len(text or "") >= 100 and unscored(row):
                update["description"] = text            # now the job can be scored
            store.update(row["uid"], **update)
            found += 1
            log.info("Company link for %s - %s: %s", row["company"], row["title"], link)
        else:
            note = ((row.get("notes") or "") + f" | {NOT_FOUND_NOTE}").strip(" |")
            store.update(row["uid"], notes=note)
    if rows:
        log.info("Found the company's own application page for %d of %d job-board matches", found, len(rows[:limit]))
    return found
