"""Read job-alert emails (LinkedIn, StepStone, Indeed, XING, ...) from your own inbox.

This never logs in to those sites: it only reads the alert emails they already send you,
via IMAP with a Gmail App Password. Alert emails rarely contain the full job description,
so these jobs are filtered on title/company/location and marked for manual review.
"""
from __future__ import annotations

import email
import imaplib
import re
from datetime import datetime, timedelta
from email.header import decode_header, make_header

from bs4 import BeautifulSoup

from ..dates import normalize_date
from ..models import Job
from .base import log

# (site, regex on the link href, group that holds a stable id)
LINK_PATTERNS = [
    ("linkedin", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")),
    ("stepstone", re.compile(r"stepstone\.de/stellenangebote--[^\s\"']*?-(\d+)-inline\.html")),
    ("indeed", re.compile(r"indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead/clk|m/viewjob)[^\s\"']*?[?&]jk=([0-9a-f]+)")),
    ("xing", re.compile(r"xing\.com/jobs/[^\s\"'?]*?-(\d+)")),
]

CLEAN_URLS = {
    "linkedin": "https://www.linkedin.com/jobs/view/{id}/",
    "indeed": "https://de.indeed.com/viewjob?jk={id}",
}


def indeed_url(link: str, job_id: str) -> str:
    """The job on the Indeed site of the alert (in.indeed.com for India, de.indeed.com for Germany)."""
    m = re.search(r"https?://((?:[a-z]{2}\.)?indeed\.(?:com|co\.in|de|co\.uk))", link or "", re.I)
    host = m.group(1).lower() if m and m.group(1).lower() not in ("indeed.com", "www.indeed.com") else "de.indeed.com"
    return f"https://{host}/viewjob?jk={job_id}"


def _lines(tag) -> list[str]:
    """Text lines of a block; separators ("|") and bare numbers (a salary split over lines) are not lines."""
    text = tag.get_text("\n", strip=True)
    return [l.strip(" |") for l in text.split("\n") if re.search(r"[A-Za-zÄÖÜäöüß]{2}", l)]


def parse_alert_html(html: str) -> list[Job]:
    soup = BeautifulSoup(html, "lxml")
    jobs: dict[str, Job] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        for site, pattern in LINK_PATTERNS:
            m = pattern.search(href)
            if not m:
                continue
            job_id = m.group(1)
            title = a.get_text(" ", strip=True)
            if len(title) < 4 or title.lower() in {"view job", "apply", "jetzt bewerben", "see all jobs"}:
                break
            # company / location usually follow the title in the same table cell
            block = a.find_parent(["td", "div", "tr"]) or a
            lines = [l for l in _lines(block) if l != title]
            company = lines[0] if lines else ""
            location = lines[1] if len(lines) > 1 else ""
            key = f"{site}:{job_id}"
            if key not in jobs:
                url = CLEAN_URLS.get(site, "").format(id=job_id) or href.split("?")[0]
                if site == "indeed":
                    url = indeed_url(href, job_id)
                jobs[key] = Job(source="email", external_id=key, company=company[:120],
                                title=title[:200], url=url, location=location[:120],
                                extra={"site": site, "needs_review": True})
            break
    return list(jobs.values())


GLASSDOOR_LINK = re.compile(r"glassdoor\.[a-z.]+/(?:partner/jobListing\.htm|job-listing/)[^\s\"']*?[?&](?:jobListingId|jl)=(\d+)")
GLASSDOOR_NOISE = re.compile(r"^(★|[\d.,]+\s*★|schnell bewerben|easy apply|einfach bewerben|neu|new|"
                             r"\d+\s*(?:t|tg|std|h|d|m|min|tage?|tagen|stunden?)\.?|\d+\+?\s*(?:t|d)|"
                             r".*[€$£].*|.*\(arbeitgeber.*|.*\(employer.*|.*schätz.*|.*est\.\)?)$", re.I)


def parse_glassdoor_html(html: str) -> list[Job]:
    """Glassdoor job-alert email: each job is one link holding company, title, location, salary, age."""
    if not html or "glassdoor" not in html.lower():
        return []
    soup = BeautifulSoup(html, "html.parser")   # keeps tables inside links (lxml would split them)
    jobs: dict[str, Job] = {}
    for a in soup.find_all("a", href=True):
        m = GLASSDOOR_LINK.search(a["href"])
        if not m:
            continue
        parts = []
        for text in a.stripped_strings:
            text = re.sub(r"\s+[\d.,]+\s*★\s*$", "", text.replace("\ufeff", "")).strip(" |")
            if text and not GLASSDOOR_NOISE.match(text) and text not in parts:
                parts.append(text)
        if len(parts) < 2:
            continue
        company, title = parts[0], parts[1]
        location = parts[2] if len(parts) > 2 else ""
        key = f"glassdoor:{m.group(1)}"
        jobs.setdefault(key, Job(source="email", external_id=key, company=company[:120], title=title[:200],
                                 url=f"https://www.glassdoor.de/job-listing/j?jl={m.group(1)}",
                                 location=location[:120], extra={"site": "glassdoor", "needs_review": True}))
    return list(jobs.values())


# Job boards whose alert emails are read with the general parser below: sender-address part -> site name.
# Every job site Job Hunter knows: read for everyone, even if config.yaml lists only some of them.
KNOWN_SENDERS = ["jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com", "jobagent.stepstone.de", "indeed",
                 "mail.xing.com", "glassdoor.com", "jobvector", "yourfirm", "jobware", "goodjobs", "kimeta",
                 "empfehlungsbund", "interamt", "karriere-familienunternehmen", "entrepreneursclub", "joblift",
                 "arbeitnow", "germantechjobs", "berlinstartupjobs", "get-in-it", "welcometothejungle", "otta",
                 "absolventa", "efinancialcareers", "jobruf", "jobs2web", "m.personio.de", "mediapioneer",
                 # India
                 "naukri", "internshala", "foundit", "monsterindia", "unstop", "wellfound", "angellist",
                 "instahyre", "cutshort", "hirist", "apna.co", "shine.com", "timesjobs", "glassdoor.co.in"]


def all_senders(cfg: dict) -> list[str]:
    """Your senders from config.yaml plus every known job site (new sites work without editing settings)."""
    return list(dict.fromkeys([*(cfg.get("senders") or []), *KNOWN_SENDERS]))


BOARD_SENDERS = {
    "jobvector": "jobvector", "yourfirm": "yourfirm", "jobware": "jobware", "goodjobs": "goodjobs",
    "kimeta": "kimeta", "empfehlungsbund": "empfehlungsbund", "interamt": "interamt",
    "karriere-familienunternehmen": "karriere-familienunternehmen", "entrepreneursclub": "karriere-familienunternehmen",
    "joblift": "joblift",
    "arbeitnow": "arbeitnow",
    "germantechjobs": "germantechjobs", "berlinstartupjobs": "berlinstartupjobs", "get-in-it": "get-in-it",
    "welcometothejungle": "welcometothejungle", "otta": "welcometothejungle", "absolventa": "absolventa",
    "efinancialcareers": "efinancialcareers", "jobruf": "jobruf",
    "jobs2web": "company-alert", "m.personio.de": "company-alert", "mediapioneer": "company-alert",
    # India
    "naukri": "naukri", "internshala": "internshala", "foundit": "foundit", "monsterindia": "foundit",
    "unstop": "unstop", "wellfound": "wellfound", "angellist": "wellfound", "instahyre": "instahyre",
    "cutshort": "cutshort", "hirist": "hirist", "apna.co": "apna", "shine.com": "shine", "timesjobs": "timesjobs",
}
NOT_A_JOB_LINK = re.compile(
    r"^(alle|weitere|mehr|more|all|show|see|view all|zur übersicht|übersicht|job[ -]?mail|job[ -]?alert|jobagent|"
    r"such(auftrag|agent|profil)|abmelden|abbestellen|unsubscribe|einstellungen|settings|profil|profile|"
    r"login|anmelden|registrieren|konto|datenschutz|privacy|impressum|imprint|agb|nutzungsbedingungen|terms|"
    r"kontakt|contact|hilfe|help|faq|newsletter|app|download|facebook|instagram|linkedin|xing|twitter|youtube|"
    r"tiktok|im browser|web ?version|online ansehen|hier klicken|click here|zur website|startseite|home|"
    r"merken|speichern|teilen|share|feedback|ratgeber|karriere-?tipps|gehalt|bestätig|aktivier|confirm|activate|"
    r"löschen|delete|verwalten|manage|bearbeiten|edit|abonnier|subscribe|newsletter)", re.I)
QUICK_APPLY = re.compile(r"^(schnellbewerbung|quick apply|easy apply|top[- ]?job|neu|new)$", re.I)
JOB_BUTTON = re.compile(r"^(zur (stelle|stellenanzeige|anzeige)|zum job|job ansehen|stelle ansehen|details|"
                        r"anzeige (ansehen|öffnen)|mehr erfahren|jetzt bewerben|bewerben|view job|apply|"
                        r"view (&|and) apply|view internship|view details|apply now|know more|check it out)\b", re.I)
SOCIAL_HOSTS = re.compile(r"facebook\.|instagram\.|twitter\.|x\.com|youtube\.|tiktok\.|linkedin\.com/company|"
                          r"xing\.com/pages|apps\.apple\.|play\.google\.", re.I)


def _is_navigation(label: str) -> bool:
    """Menu/settings links are short; a long label or one with (m/w/d) is a job title even if it
    starts with a word like 'Datenschutz' (Datenschutzkoordinator ...)."""
    if re.search(r"\([mwfdx]/", label, re.I):
        return False
    if re.search(r"bestätig|aktivier|\bconfirm|\bactivate|abbestell|unsubscribe", label, re.I):
        return True                     # "E-Mail-Adresse bestätigen und Job-Newsletter aktivieren"
    return bool(NOT_A_JOB_LINK.match(label)) and len(label) <= 40


def board_for_sender(sender: str) -> str:
    sender = (sender or "").lower()
    return next((site for key, site in BOARD_SENDERS.items() if key in sender), "")


def parse_board_html(html: str, site: str) -> list[Job]:
    """General reader for job-board alert emails (jobvector, Jobware, kimeta, Interamt ...).
    Each job is a link whose text is the job title (or a 'view job' button under the title);
    company and location are the next lines in the same block. Navigation links are skipped."""
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    jobs: dict[str, Job] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.startswith("http") or SOCIAL_HOSTS.search(href) or re.match(r"https?://[^/]+/?$", href):
            continue                                       # social links and plain home-page links
        label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        own = [l for l in _lines(a) if not NOISE_LINE.match(l) and not QUICK_APPLY.match(l)]
        if len(own) >= 2 and not JOB_BUTTON.match(own[0]):
            # the whole job card is one link (jobvector): title, company, salary, town on separate lines
            title, rest = own[0], [l for l in own[1:] if not _is_navigation(l)]
            company = rest[0] if len(rest) > 1 else ""          # one line under the title = the town
            location = rest[-1] if rest else ""
            key = _job_id(site, href, title, company)
            if 8 <= len(title) <= 200 and not _is_navigation(title):
                jobs.setdefault(key, Job(source="email", external_id=key, company=company[:120],
                                         title=title[:200], url=href, location=location[:120],
                                         extra={"site": site, "needs_review": True}))
            continue
        block = a.find_parent(["td", "tr", "div", "li", "table"]) or a
        lines = [l for l in _lines(block) if not NOISE_LINE.match(l) and not JOB_BUTTON.match(l)]
        if JOB_BUTTON.match(label):
            title = lines[0] if lines else ""
        else:
            title = label
        if label and len(lines) <= 1:
            # title alone in its cell, company and town in the next rows of the same card (kimeta)
            card = a.find_parent("table")
            if card is not None:
                after = _lines(card)
                if title in after:
                    after = after[after.index(title) + 1:]
                    lines = [title] + [l for l in after if not NOISE_LINE.match(l)][:2]
        if not (8 <= len(title) <= 200) or _is_navigation(title) or JOB_BUTTON.match(title) \
                or not re.search(r"[A-Za-zÄÖÜäöüß]{3}", title) or URL_RE.match(title) \
                or re.sub(r"[^a-z]", "", title.lower()) in (site.replace("-", ""), re.sub(r"[^a-z]", "", site + "de")):
            continue
        rest = [l for l in lines if l != title and not _is_navigation(l)]
        company = rest[0] if rest else ""
        location = rest[1] if len(rest) > 1 else ""
        key = _job_id(site, href, title, company)
        jobs.setdefault(key, Job(source="email", external_id=key, company=company[:120], title=title[:200],
                                 url=href, location=location[:120], extra={"site": site, "needs_review": True}))
    return list(jobs.values())


MD_LINK = re.compile(r"\[\s*([^\]\n]{3,200}?)\s*\]\((https?://[^)\s]+)[^)]*\)")


def _clean_url(url: str) -> str:
    return re.sub(r"[?&]utm_[^#]*$", "", url)


def parse_board_text(text: str, site: str) -> list[Job]:
    """Plain-text part of job-board alerts written as [Job title](link), then company and location lines
    (yourfirm and others). Gives the board's own job link instead of a tracking link."""
    jobs: dict[str, Job] = {}
    matches = list(MD_LINK.finditer(text or ""))
    for i, m in enumerate(matches):
        title, url = re.sub(r"[*_]+", "", m.group(1)).strip(), m.group(2)
        if not (8 <= len(title) <= 200) or _is_navigation(title) or JOB_BUTTON.match(title):
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        lines = [l.strip(" |*") for l in text[m.end():end].splitlines()]
        lines = [l for l in lines if l and not NOISE_LINE.match(l) and not _is_navigation(l)][:2]
        if not lines:                       # a link with nothing under it is a menu link, not a job
            continue
        company = lines[0]
        location = lines[1] if len(lines) > 1 else ""
        key = _job_id(site, url, title, company)
        jobs.setdefault(key, Job(source="email", external_id=key, company=company[:120], title=title[:200],
                                 url=_clean_url(url), location=location[:120],
                                 extra={"site": site, "needs_review": True}))
    return list(jobs.values())


URL_RE = re.compile(r"https?://\S+")
JOB_HOSTS = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/|click\.stepstone\.de/|stepstone\.de/stellenangebote|"
                       r"indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead)|xing\.com/(?:jobs/|m/)", re.I)
NOT_JOB_LABEL = re.compile(r"^(see all|manage|unsubscribe|help|terms|privacy|contact|facebook|instagram|youtube|"
                           r"twitter|tiktok|blog|xing|learn why|edit|update profile|view message|change|"
                           r"read the full|report this|because you viewed)", re.I)
NOISE_LINE = re.compile(
    r"^(hi |hallo |here.s a job|recommended for you|your job alert|\d+\+? new jobs|i.m interested|"
    r"this company is actively hiring|\d+ school alums?|\d+ connections?|actively recruiting|promoted|easy apply|"
    r"boost your chances|you.re also a good match|view job|apply|jetzt bewerben|"
    r"\d+ (?:days?|hours?|weeks?) ago|vor \d+|new$|neu$|[\d.,+]+ employees|befristet|unbefristet|"
    r"teilzeit|vollzeit|minijob$|homeoffice|remote$|[\d .,–-]+€|.*€/jahr|.*\(geschätzt|"
    # the sentence above the first job of a LinkedIn alert, and Indeed's badges between company and link
    r".{2,120} is hiring for an? .{2,160} role\b|this is based on your alert|easily apply|einfach bewerben|"
    r"schnellbewerbung|just posted|gerade veröffentlicht|today$|heute$)", re.I)


def _job_id(site: str, url: str, title: str, company: str) -> str:
    if site == "linkedin":
        m = re.search(r"jobs/view/(\d+)", url)
        if m:
            return f"linkedin:{m.group(1)}"
    if site == "indeed":
        m = re.search(r"[?&]jk=([0-9a-f]+)", url)
        if m:
            return f"indeed:{m.group(1)}"
    # tracking links change per email, so identify the job by its title + company
    key = re.sub(r"\W+", " ", f"{title} {company}".lower()).strip()
    return f"{site}:{key}"


def _site(url: str) -> str:
    for name in ("linkedin", "stepstone", "indeed", "xing"):
        if name in url.lower():
            return name
    return "email"


def _is_sentence(line: str) -> bool:
    return len(line) > 60 or (len(line.split()) >= 6 and bool(re.search(r"[.!?]$|[.!?] \w", line)))   # not 'St. Gallen'


def tidy_company(name: str) -> str:
    """'at Riverty in' -> 'Riverty' (alerts written as 'Senior Data Analyst at Riverty in Bielefeld')."""
    name = re.sub(r"^(?:at|bei)\s+", "", (name or "").strip(), flags=re.I)
    return re.sub(r"\s+in$", "", name, flags=re.I).strip()


def parse_alert_text(text: str) -> list[Job]:
    """Parse the plain-text part of alert emails: blocks of title / company / location, then a link."""
    jobs: dict[str, Job] = {}
    buffer: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if set(line) <= set("-~=_ "):  # separator line
            buffer = []
            continue
        url_match = URL_RE.search(line)
        if not url_match:
            if not NOISE_LINE.match(line):
                buffer.append(line)
            continue
        url = url_match.group(0).rstrip(").,]>")
        label = line[:url_match.start()].strip(" :[")
        is_job_link = JOB_HOSTS.search(url) and (not label or label.lower().startswith(("view job", "apply")))
        if label and not label.lower().startswith(("view job", "apply")) and not NOT_JOB_LABEL.match(label):
            buffer.append(label)
            is_job_link = False
        if is_job_link and 2 <= len(buffer) <= 6:
            title, company = buffer[0], buffer[1]
            location = buffer[2] if len(buffer) > 2 else ""
            site = _site(url)
            if site == "indeed" and " - " in company:            # Indeed writes 'Lieferando - Berlin-Kreuzberg'
                company, location = (part.strip() for part in company.rsplit(" - ", 1))
            elif _is_sentence(location):                         # a piece of the ad text, not a town
                location = ""
            clean = CLEAN_URLS.get(site, "")
            job_key = _job_id(site, url, title, company)
            if clean and job_key.split(":", 1)[1].isalnum():
                url = indeed_url(url, job_key.split(":", 1)[1]) if site == "indeed" else \
                    clean.format(id=job_key.split(":", 1)[1])
            jobs.setdefault(job_key, Job(source="email", external_id=job_key, company=company[:120],
                                         title=title[:200], url=url, location=location[:120],
                                         extra={"site": site, "needs_review": True}))
        buffer = []
    return list(jobs.values())


def _body_text(msg) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return ""


def _body_html(msg) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return ""


# Lines of an alert email that are not jobs (StepStone: "We found these new jobs that match your search",
# with a match badge like "Good Fit" read as the company).
NOT_A_JOB_TITLE = re.compile(r"^\s*(we found|we have found|new jobs (that|for)|jobs (that )?match|your job ?alert|"
                             r"wir haben .* jobs|neue jobs|passende jobs|see all|alle jobs|view all|more jobs)", re.I)
MATCH_BADGE = re.compile(r"^\s*(good|strong|great|perfect|top|best|excellent)\s+(fit|match)\s*$|"
                         r"^\s*(pflichtpraktikum|praktikum)\s*:", re.I)


def real_job(job: Job) -> bool:
    return bool(job.title) and not NOT_A_JOB_TITLE.search(job.title) and not MATCH_BADGE.search(job.company or "")


def sender_site(sender: str) -> str:
    """The job site that sent an alert email: 'jobalerts-noreply@linkedin.com' -> 'linkedin'."""
    s = (sender or "").lower()
    m = re.search(r"@([\w.-]+)", s)
    host = m.group(1) if m else s
    for key in ("linkedin", "stepstone", "indeed", "xing", "glassdoor", "naukri", "foundit", "monsterindia",
                "interamt", "absolventa", "kimeta", "yourfirm", "jobware", "jobvector", "germantechjobs", "get-in-it",
                "welcometothejungle", "otta", "wellfound", "angellist", "efinancialcareers", "jobruf", "instahyre",
                "cutshort", "hirist", "shine", "timesjobs", "internshala", "empfehlungsbund", "goodjobs", "joblift",
                "karriere-familienunternehmen", "entrepreneursclub", "mediapioneer", "unstop", "apna",
                "berlinstartupjobs", "arbeitnow"):
        if key in host:
            return key
    if "jobs2web" in host or "personio" in host:
        return "company-alert"
    parts = host.split(".")
    return parts[-2] if len(parts) >= 2 else host[:30]


SEARCH_PAGE = re.compile(r"suchergebnisse|search results|jobs? (?:für|for) you$|^(?:alle|all) jobs|weekly job digest", re.I)


def not_a_job(job: Job) -> bool:
    """Links in alert emails that lead to a list of search results, not to one job ad (StepStone 'Deine
    Suchergebnisse für …', hirist '…-jobs-17730.html' newsletter pages)."""
    text = f"{job.title} {job.company}"
    if SEARCH_PAGE.search(job.company or "") or SEARCH_PAGE.search(job.title or ""):
        return True
    url = (job.url or "").lower()
    if "hirist" in url and re.search(r"/k/[a-z0-9-]+-jobs-\d+\.html", url.replace("%2f", "/")):
        return True
    return bool(re.fullmatch(r"\s*[^,–]{3,60},\s*–?\s*", text))     # "Data Analyst, –": a heading, no company


def fetch(cfg: dict, address: str, app_password: str) -> list[Job]:
    if not (address and app_password):
        log.warning("Email alerts enabled but GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set")
        return []
    since = (datetime.now() - timedelta(days=cfg.get("days_back", 2))).strftime("%d-%b-%Y")
    jobs: dict[str, Job] = {}
    with imaplib.IMAP4_SSL(cfg.get("imap_host", "imap.gmail.com"), timeout=60) as imap:   # never wait forever
        imap.login(address, app_password)
        imap.select(cfg.get("folder", "INBOX"), readonly=True)  # read-only: nothing is changed
        for sender in all_senders(cfg):
            status, data = imap.search(None, "SINCE", since, "FROM", f'"{sender}"')
            if status != "OK":
                continue
            nums = data[0].split()
            seen, read_now = cfg.get("_seen"), cfg.get("_read_now")
            ids = {}
            if seen is not None and nums:            # emails read in an earlier run: skip (their jobs are saved)
                _, heads = imap.fetch(b",".join(nums), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                for item in heads:
                    if isinstance(item, tuple):
                        ids[item[0].split()[0]] = (email.message_from_bytes(item[1]).get("Message-ID") or "").strip()
                nums = [n for n in nums if not ids.get(n) or ids[n] not in seen]
            for num in nums:
                _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
                msg = email.message_from_bytes(msg_data[0][1])
                if read_now is not None and ids.get(num):
                    read_now.append(ids[num])
                subject = str(make_header(decode_header(msg.get("Subject", ""))))
                html_body = _body_html(msg)
                board = board_for_sender(msg.get("From", "") or sender)
                if board:
                    found = parse_board_text(_body_text(msg), board) or parse_board_html(html_body, board)
                else:
                    found = parse_glassdoor_html(html_body) or parse_alert_text(_body_text(msg)) or \
                        parse_alert_html(html_body)
                sent = normalize_date(msg.get("Date", ""))
                via = sender_site(msg.get("From", "") or sender)
                for job in [j for j in found if real_job(j)]:
                    job.company = tidy_company(job.company)
                    job.extra["email_subject"] = subject
                    job.extra["via"] = via                     # the site whose alert email this was
                    job.posted_at = job.posted_at or sent      # alert emails list jobs from the last day
                    jobs.setdefault(job.external_id, job)
    log.info("Email alerts: %d jobs", len(jobs))
    return [j for j in jobs.values() if not not_a_job(j)]
