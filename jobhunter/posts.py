"""Jobs from LinkedIn hiring posts ("We're hiring a Data Analyst ...").

The social reader (social.py) opens LinkedIn post searches such as "hiring data analyst germany" in your own
Chrome and, besides links to careers pages, now reads each post: which role, which company, where to apply.
Every post gets a check, because posts can be fake too (fees, Telegram/WhatsApp contacts, "comment
interested" bait):
  - looks genuine:   posted by the company page or by someone who works there, and/or the apply link goes to the
                     company's own careers page or job system
  - check carefully: no clear sign either way (no apply link, a personal Gmail address, comment bait ...)
  - likely fake:     asks for money, only Telegram/WhatsApp, "no interview needed", crypto/earn-fast wording
                     -> never added
The jobs then go through the same filters and scoring as every other job. Nothing is liked, commented,
followed or sent: the job page shows the post and the poster's profile so YOU can follow or message them.
Saved in data/post-jobs.json (on your laptop only).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from .config import DATA_DIR
from .models import Job

POSTS_JS = r"""() => {
  const out = [], seen = new Set();
  const boxes = document.querySelectorAll(
    '[data-urn*="urn:li:activity"], [data-id*="urn:li:activity"], div.feed-shared-update-v2, [role="article"]');
  for (const el of boxes) {
    const attr = (el.getAttribute('data-urn') || el.getAttribute('data-id') || '') + ' ' +
                 ([...el.querySelectorAll('[data-urn],[data-id]')].map(x => (x.getAttribute('data-urn') || '') +
                  (x.getAttribute('data-id') || '')).join(' '));
    const m = attr.match(/urn:li:(?:activity|ugcPost|share):\d+/);
    if (!m || seen.has(m[0])) continue;
    seen.add(m[0]);
    const pick = sels => { for (const s of sels) { const x = el.querySelector(s); if (x && x.innerText.trim()) return x.innerText.trim(); } return ''; };
    const actor = el.querySelector('a.update-components-actor__meta-link, .update-components-actor__container a[href*="/in/"], ' +
                                   '.update-components-actor__container a[href*="/company/"], a[href*="/in/"], a[href*="/company/"]');
    out.push({
      urn: m[0],
      author: pick(['.update-components-actor__title span[aria-hidden="true"]', '.update-components-actor__name span[aria-hidden="true"]',
                    '.update-components-actor__title', '.update-components-actor__name']),
      headline: pick(['.update-components-actor__description span[aria-hidden="true"]', '.update-components-actor__description']),
      author_url: actor ? actor.href : '',
      text: pick(['.update-components-text', '.feed-shared-update-v2__description', '.feed-shared-inline-show-more-text',
                  '.feed-shared-text']) || el.innerText.trim(),
      links: [...el.querySelectorAll('a[href]')].map(a => a.href),
    });
  }
  return out;
}"""

HIRING = re.compile(r"\b(?:we(?:'| a)?re hiring|we are hiring|now hiring|#hiring|hiring|is hiring|looking for|"
                    r"open (?:position|role)|job opening|join (?:our|the) team|vacanc|we(?:'| a)re growing|"
                    r"wir suchen|stellenangebot|(?:apply|bewirb dich) (?:now|here|jetzt)|opportunit)", re.I)
ROLE_WORDS = ["data analyst", "data engineer", "data scientist", "analytics engineer", "bi analyst", "bi developer",
              "business intelligence", "business analyst", "machine learning engineer", "ml engineer", "ai engineer",
              "data architect", "database developer", "etl developer", "software engineer", "python developer",
              "reporting analyst", "product analyst", "marketing analyst", "financial analyst", "data analytics"]
PREFIX = (r"(?:(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|head of|working student|werkstudent(?:in)?|"
          r"student(?:ische)?|intern|praktikant(?:in)?|trainee|graduate|entry[- ]level|mid[- ]level)\s+)?")
SUFFIX = (r"(?:\s+(?:intern(?:ship)?|working student|werkstudent(?:in)?|trainee|praktikum))?"
          r"(?:\s*\((?:m/w/d|w/m/d|f/m/d|m/f/d|m/f/x|f/m/x|all genders?|d/f/m|w/m/x)\))?")
SKIP_COMPANY = re.compile(r"^(?:the|our|a|an|my|your|this|team|we|us|you|linkedin|hiring|germany|berlin|munich|"
                          r"remote|data|it|tech|job|jobs|career|careers|people|hr)$", re.I)
COMPANY_IN_HEADLINE = re.compile(r"(?:\bat\b|@|\bbei\b|\|)\s*([A-Z0-9][\w&.'\-]*(?:\s+[A-Z0-9][\w&.'\-]*){0,3})")
COMPANY_IN_TEXT = re.compile(r"(?:\bat\b|@|\bbei\b|\bjoin\b)\s+(?:the\s+|our\s+)?([A-Z0-9][\w&.'\-]*(?:\s+[A-Z0-9][\w&.'\-]*){0,2})")
RECRUITER = re.compile(r"recruit|talent|hiring|people (?:partner|operations)|hr\b|human resources|personal|"
                       r"head of|manager|lead|founder|ceo|cto|director|team ?lead", re.I)
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
FREE_MAIL = re.compile(r"^(?:gmail|googlemail|yahoo|outlook|hotmail|live|gmx|web|aol|icloud|proton(?:mail)?|"
                       r"rediffmail|ymail)\.", re.I)
ATS_HOSTS = re.compile(r"greenhouse\.io|lever\.co|ashbyhq\.com|personio\.(?:de|com)|myworkdayjobs\.com|"
                       r"smartrecruiters\.com|successfactors|teamtailor\.com|recruitee\.com|join\.com|workable\.com|"
                       r"softgarden|onlyfy|bamboohr\.com|jobvite\.com|icims\.com|breezy\.hr|dvinci|rexx|"
                       r"concludis|taleo|oraclecloud\.com/hcmUI|jobs\.|careers?\.|karriere\.", re.I)
LINKEDIN_JOB = re.compile(r"https?://(?:[a-z]+\.)?linkedin\.com/jobs/view/(\d+)")

RED_FLAGS = [
    (r"registration fee|processing fee|training fee|joining fee|pay (?:a |the )?(?:small )?fee|security deposit|"
     r"refundable (?:amount|deposit)|pay (?:for|to get) (?:the )?(?:job|training|visa)", "asks you to pay money"),
    (r"telegram|whats ?app|wa\.me/|t\.me/", "contact only through Telegram/WhatsApp"),
    (r"no interview|without (?:an )?interview|guaranteed (?:job|placement|offer)|100 ?% (?:job|placement)",
     "promises a job without an interview"),
    (r"earn (?:up to )?[$€₹£]?\s?\d[\d,.]*\s?[kK]?\s*(?:per|/|a)\s*(?:day|week|hour)|work from home and earn|"
     r"easy money|daily (?:payout|income)", "earn-money-fast wording"),
    (r"\bcrypto\b|\bforex\b|investment opportunity|\bmlm\b|binary option", "crypto / investment wording"),
]
BAIT = re.compile(r"(?:comment|type|write)\s+[\"'“]?(?:interested|yes|me|cv|hire me)[\"'”]?|"
                  r"drop (?:your|a) (?:cv|resume|email)(?: id)? in (?:the )?comments|"
                  r"like (?:and|&) share|follow (?:me|us) (?:for|to get) (?:more )?(?:jobs|updates)|repost (?:for|to)", re.I)
FAKE = {"asks you to pay money", "contact only through Telegram/WhatsApp", "promises a job without an interview",
        "earn-money-fast wording", "crypto / investment wording"}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("…see more", " ").replace("…more", " ")).strip()


def roles(text: str, wanted: list[str] = ()) -> list[str]:
    """The job titles a hiring post names ('Senior Data Analyst (m/w/d)'), at most 3."""
    words = sorted({w.lower() for w in list(wanted) + ROLE_WORDS if len(w) > 3}, key=len, reverse=True)
    found: list[tuple[int, str]] = []
    for word in words:
        for m in re.finditer(PREFIX + re.escape(word) + r"s?" + SUFFIX, text, re.I):
            title = re.sub(r"\s+", " ", m.group(0)).strip(" -–:,.")
            title = " ".join(w if w.isupper() or "/" in w or w.startswith("(") else w[:1].upper() + w[1:]
                             for w in title.split())
            low = title.lower()
            if not any(low in o.lower() or o.lower() in low for _, o in found):
                found.append((m.start(), title))
    return [title for _, title in sorted(found)][:3]          # in the order the post names them


def _company_from_link(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    path = [p for p in urlparse(url).path.split("/") if p]
    if re.search(r"greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|join\.com|workable\.com|"
                 r"recruitee\.com|teamtailor\.com", host) and path:
        name = path[0]
    elif host.endswith(("personio.de", "personio.com", "myworkdayjobs.com", "bamboohr.com", "recruitee.com",
                        "teamtailor.com", "softgarden.io", "jobs.personio.de")):
        name = host.split(".")[0]
    else:
        parts = [p for p in host.split(".") if p not in ("jobs", "careers", "career", "karriere", "apply", "de",
                                                       "com", "io", "eu", "net", "org", "co", "uk", "in")]
        name = parts[-1] if parts else ""
    return name.replace("-", " ").replace("_", " ").title() if name else ""


def _same(a: str, b: str) -> bool:
    a, b = re.sub(r"[^a-z0-9]", "", (a or "").lower()), re.sub(r"[^a-z0-9]", "", (b or "").lower())
    return bool(a and b) and (a in b or b in a)


def company_of(post: dict, apply_url: str) -> str:
    author_url = post.get("author_url") or ""
    if "/company/" in author_url and post.get("author"):
        return post["author"].split("\n")[0].strip()
    for pattern, source in ((COMPANY_IN_HEADLINE, post.get("headline") or ""), ):
        for m in pattern.finditer(source):
            name = m.group(1).strip(" .,|-")
            if not SKIP_COMPANY.match(name.split()[0]):
                return name
    if apply_url and not LINKEDIN_JOB.match(apply_url):
        name = _company_from_link(apply_url)
        if name:
            return name
    for m in COMPANY_IN_TEXT.finditer(post.get("text") or ""):
        name = m.group(1).strip(" .,|-!")
        if not SKIP_COMPANY.match(name.split()[0]):
            return name
    return ""


def check(post: dict, company: str, apply_url: str) -> tuple[str, list[str]]:
    """('looks genuine' | 'check carefully' | 'likely fake', reasons)."""
    text, headline = post.get("text") or "", post.get("headline") or ""
    bad = [why for pattern, why in RED_FLAGS if re.search(pattern, text, re.I)]
    good: list[str] = []
    careful: list[str] = []
    if BAIT.search(text):
        careful.append("asks for comments/likes instead of a real application")
    emails = [m.group(1).lower() for m in EMAIL.finditer(text)]
    if any(FREE_MAIL.match(d) for d in emails):
        careful.append("uses a personal email address (Gmail, Yahoo ...) for a company job")
    if any(company and _same(d.split(".")[0], company) for d in emails):
        good.append(f"email address is on {company}'s own domain")
    if "/company/" in (post.get("author_url") or ""):
        good.append("posted by the company's own LinkedIn page")
    elif company and _same(company, headline) and RECRUITER.search(headline):
        good.append(f"posted by someone who works at {company} ({_clean(headline)[:80]})")
    elif company and _same(company, headline):
        good.append(f"the poster works at {company}")
    if apply_url:
        host = (urlparse(apply_url).hostname or "").lower()
        if LINKEDIN_JOB.match(apply_url):
            good.append("links to a LinkedIn job ad")
        elif ATS_HOSTS.search(apply_url) or (company and _same(company, host)):
            good.append("apply link goes to the company's careers page / job system")
        else:
            careful.append(f"apply link goes to {host}, not clearly the company's site")
    else:
        careful.append("no apply link: apply through the post or the poster")
    if bad:
        return "likely fake", bad + careful
    if good and not careful:
        return "looks genuine", good
    if good:
        return ("looks genuine" if len(good) >= 2 else "check carefully"), good + careful
    return "check carefully", careful or ["no sign that the poster works at the company"]


def _place(text: str, region: str) -> tuple[str, bool]:
    remote = bool(re.search(r"\b(?:remote|home ?office|work from home|wfh)\b", text, re.I))
    if region == "india":
        from .region import INDIA_PLACES
        m = INDIA_PLACES.search(text)
        return (m.group(0) if m else ("Remote" if remote else "")), remote
    from .filters import FAR_AWAY, FOREIGN, IN_GERMANY
    city = re.search(r"\b(Berlin|Hamburg|M[üu]nchen|Munich|K[öo]ln|Cologne|Frankfurt|Stuttgart|D[üu]sseldorf|"
                     r"Leipzig|Dresden|Hannover|N[üu]rnberg|Bremen|Essen|Dortmund|Bonn|Mannheim|Karlsruhe|"
                     r"Heidelberg|Potsdam|Aachen|Freiburg|Wiesbaden|Mainz|Augsburg|M[üu]nster)\b", text)
    if city:
        return f"{city.group(1)}, Germany", remote
    if IN_GERMANY.search(text):
        return "Germany", remote
    for pattern in (FOREIGN, FAR_AWAY):
        m = pattern.search(text)
        if m:
            return m.group(0), remote
    return ("Remote" if remote else ""), remote


def parse(post: dict, wanted: list[str] = (), region: str = "germany") -> list[dict]:
    """A post -> 0..3 job records (with the check). Not a hiring post -> []."""
    from .social import job_links
    text = _clean(post.get("text"))
    if not text or not HIRING.search(text):
        return []
    titles = roles(text, wanted)
    if not titles:
        return []
    links = [u for u in post.get("links") or [] if u]
    linkedin_job = next((m.group(0) for u in links for m in [LINKEDIN_JOB.match(u)] if m), "")
    apply_url = next(iter(job_links(links, text)), "") or linkedin_job
    company = company_of({**post, "text": text}, apply_url)
    verdict, reasons = check({**post, "text": text}, company, apply_url)
    urn = post.get("urn") or ""
    post_url = f"https://www.linkedin.com/feed/update/{urn}/" if urn else ""
    location, remote = _place(text, region)
    author_url = (post.get("author_url") or "").split("?")[0]
    return [{"urn": urn, "title": title, "company": company or "(company not named)", "location": location,
             "remote": remote, "apply_url": apply_url, "post_url": post_url, "text": text[:4000],
             "poster": _clean(post.get("author"))[:80], "poster_headline": _clean(post.get("headline"))[:160],
             "poster_url": author_url, "verdict": verdict, "reasons": reasons} for title in titles]


def _path() -> Path:
    return DATA_DIR / "post-jobs.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _job(rec: dict) -> Job:
    slug = re.sub(r"[^a-z0-9]+", "-", rec["title"].lower()).strip("-")
    return Job(source="linkedin-post", external_id=f"{rec['urn']}#{slug}", company=rec["company"],
               title=rec["title"], url=rec["apply_url"] or rec["post_url"], apply_url=rec["apply_url"],
               location=rec["location"], remote=rec["remote"], posted_at=rec.get("first", ""),
               description=rec["text"], extra={"post": rec})


def save(posts: list[dict], wanted: list[str] = (), region: str = "germany") -> dict:
    """Read posts -> data/post-jobs.json. Returns counts."""
    data = _load()
    today = dt.date.today().isoformat()
    counts = {"posts": len(posts), "jobs": 0, "fake": 0, "new": 0}
    for post in posts:
        for rec in parse(post, wanted, region):
            if rec["verdict"] == "likely fake":
                counts["fake"] += 1
                continue
            uid = _job(rec).uid
            counts["jobs"] += 1
            if uid not in data:
                counts["new"] += 1
                rec["first"] = today
            data[uid] = {**data.get(uid, {}), **rec, "last": today}
    cutoff = (dt.date.today() - dt.timedelta(days=60)).isoformat()
    data = {k: v for k, v in data.items() if v.get("last", today) >= cutoff}
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return counts


def recent_jobs(days: int = 21) -> list[Job]:
    """Jobs from hiring posts seen in the last `days` days (for the normal job search)."""
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return [_job(rec) for rec in _load().values() if rec.get("last", "") >= cutoff]


def info(uid: str) -> dict | None:
    """For the job page: the post, the poster and the check."""
    return _load().get(uid)
