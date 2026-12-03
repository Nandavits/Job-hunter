"""Social reader: looks through LinkedIn and Instagram posts for job sites and careers pages.

You switched this on yourself (config.yaml: social: enabled: true) and accept the risk: LinkedIn and Instagram
do not allow automated reading and may restrict or ban an account that does it. To keep that risk low it is
read-only and slow:
  - it runs in its own Chrome profile (data/social-profile), where YOU signed in once (`social-login`);
    Job Hunter never types a password,
  - it only opens the search / hashtag pages listed in config.yaml (default: LinkedIn posts for "hiring <your job
    titles>"), scrolls a few times with human-like pauses, and reads what is shown; it never likes, comments,
    posts, messages, connects or follows (the dashboard shows you the poster's profile to follow yourself),
  - it stops at once on a login wall or security check (captcha, "verify it's you"); you solve those yourself,
  - at most a few pages every few hours (Windows scheduled task from social-setup.bat).

What it does with the links: links to careers pages on job systems Job Hunter reads (Greenhouse, Lever,
Personio, Workday, SuccessFactors ...) are added to the company list and searched on the next run. Other job
sites and careers pages go to data/social-finds.json and are shown on the dashboard's Charts page.
Hiring posts themselves become jobs (posts.py: role, company, apply link and a fake-job check); for those
the poster's name, headline and profile link are kept on your laptop so you can contact them.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import random
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .config import DATA_DIR

log = logging.getLogger("jobhunter")

DEFAULT_PAGES = [
    "https://www.linkedin.com/search/results/content/?keywords=data%20analyst%20jobs%20germany&sortBy=%22date_posted%22",
    "https://www.linkedin.com/search/results/content/?keywords=hiring%20data%20engineer%20germany&sortBy=%22date_posted%22",
    "https://www.linkedin.com/search/results/content/?keywords=job%20portals%20germany%20english&sortBy=%22date_posted%22",
    "https://www.instagram.com/explore/tags/jobsingermany/",
    "https://www.instagram.com/explore/tags/germanyjobs/",
]
SOCIAL = re.compile(r"(^|\.)(linkedin\.com|lnkd\.in|instagram\.com|facebook\.com|fb\.com|twitter\.com|x\.com|"
                    r"t\.co|youtube\.com|youtu\.be|tiktok\.com|threads\.net|google\.[a-z.]+|gstatic\.com|"
                    r"apple\.com|microsoft\.com|cdninstagram\.com|licdn\.com|bit\.ly|linktr\.ee)$", re.I)
JOBBY = re.compile(r"job|career|karriere|stellen|jobs|hiring|recruit|vacanc|bewerb|talent|greenhouse|lever\.co|"
                   r"ashbyhq|personio|workday|myworkdayjobs|smartrecruiters|successfactors|teamtailor|recruitee|"
                   r"join\.com|workable|softgarden|stepstone|indeed|xing|absolventa|arbeitsagentur", re.I)
DOMAIN_IN_TEXT = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:de|com|io|eu|net|org|jobs|careers|work|ai))\b(/[^\s\"'<>)]*)?",
                            re.I)
BLOCKED = re.compile(r"/checkpoint/|/challenge|captcha|/login|/uas/|accounts/login|authwall|"
                     r"verify (it'?s|that it'?s) you|security check|unusual activity", re.I)


def hiring_pages(titles: list[str], region: str = "germany", per_run: int = 3) -> list[str]:
    """LinkedIn post searches for 'hiring <title> <country>', rotating through ALL titles: each run takes the next
    `per_run` titles (remembered in data/social-rotation.json). No titles -> the default pages."""
    titles = [t for t in dict.fromkeys(t.strip() for t in titles) if t]
    if not titles:
        return list(DEFAULT_PAGES)
    state = DATA_DIR / "social-rotation.json"
    try:
        start = int(json.loads(state.read_text(encoding="utf-8")).get("next", 0)) % len(titles)
    except (OSError, ValueError, AttributeError):
        start = 0
    take = [titles[(start + i) % len(titles)] for i in range(min(per_run, len(titles)))]
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"next": (start + len(take)) % len(titles)}), encoding="utf-8")
    except OSError:
        pass
    country = "india" if region == "india" else "germany"
    return [f"https://www.linkedin.com/search/results/content/?keywords=hiring%20{t.replace(' ', '%20')}"
            f"%20{country}&sortBy=%22date_posted%22" for t in take]


def _real_url(url: str) -> str:
    """Unwrap tracking redirects (linkedin.com/redir/..., l.instagram.com/?u=...)."""
    try:
        p = urlparse(url)
        q = parse_qs(p.query)
        for key in ("url", "u", "q", "dest"):
            if key in q and q[key][0].startswith("http"):
                return unquote(q[key][0])
    except ValueError:
        pass
    return url


def job_links(links: list[str], text: str = "") -> list[str]:
    """Links (and web addresses written in post text) that point at job sites or careers pages."""
    out: list[str] = []
    candidates = [_real_url(u) for u in links if u and u.startswith("http")]
    candidates += ["https://" + m.group(1) + (m.group(2) or "") for m in DOMAIN_IN_TEXT.finditer(text or "")]
    for url in candidates:
        host = (urlparse(url).hostname or "").lower()
        if not host or SOCIAL.search(host):
            continue
        if JOBBY.search(url) and url not in out:
            out.append(url.split("#")[0])
    return out


def _finds_path() -> Path:
    return DATA_DIR / "social-finds.json"


def save_finds(urls: list[str], page: str) -> tuple[int, int]:
    """Company boards Job Hunter can read go to the company list; everything else to social-finds.json."""
    from .discovery import learn
    added = learn([{"url": u, "company": urlparse(u).hostname or u} for u in urls])
    try:
        data = json.loads(_finds_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    today = dt.date.today().isoformat()
    new = 0
    for url in urls:
        host = (urlparse(url).hostname or "").lower().removeprefix("www.")
        entry = data.setdefault(host, {"first": today, "seen": 0, "example": url, "where": ""})
        if entry["seen"] == 0:
            new += 1
        entry.update(seen=entry["seen"] + 1, last=today,
                     where="LinkedIn" if "linkedin" in page else "Instagram" if "instagram" in page else page[:40])
    _finds_path().parent.mkdir(parents=True, exist_ok=True)
    _finds_path().write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return added, new


def finds() -> list[dict]:
    """For the dashboard: job sites seen in posts, most often first."""
    try:
        data = json.loads(_finds_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [{"site": k, **v} for k, v in data.items()]
    return sorted(rows, key=lambda r: (-r.get("seen", 0), r["site"]))


def _pause(low: float, high: float) -> None:
    time.sleep(random.uniform(low, high))


# LinkedIn/Instagram get their OWN browser profile, made and always opened by Chrome. (The application
# browser profile had been opened by Edge and by Chrome; Chrome then cannot store sign-in cookies there.)
PROFILE = "social-profile"


def _browser_exe(profile_dir: Path) -> str:
    """The SAME browser the reader opens this profile with (cookies saved by Edge cannot be read by Chrome and the
    other way round): the one recorded in the profile (.jobhunter-browser), else Chrome (the reader tries Chrome first)."""
    import os
    import shutil
    chrome = [Path(os.environ.get(v, "")) / "Google/Chrome/Application/chrome.exe"
              for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    edge = [Path(os.environ.get(v, "")) / "Microsoft/Edge/Application/msedge.exe"
            for v in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
    try:
        used = (profile_dir / ".jobhunter-browser").read_text(encoding="utf-8").strip()
    except OSError:
        used = "chrome"
    for exe in (edge + chrome) if used == "msedge" else (chrome + edge):
        if exe.is_file():
            return str(exe)
    return shutil.which("chrome") or shutil.which("msedge") or shutil.which("google-chrome") or ""


def sign_in() -> None:
    """Open Job Hunter's browser profile as a NORMAL browser window (not remote-controlled: LinkedIn's sign-in
    page freezes with "Debugger paused" under remote control). You sign in, then close the window."""
    import subprocess
    profile_dir = DATA_DIR / PROFILE
    profile_dir.mkdir(parents=True, exist_ok=True)
    exe = _browser_exe(profile_dir)
    if exe:
        try:                                  # the reader opens this profile with the same browser later
            (profile_dir / ".jobhunter-browser").write_text("msedge" if "msedge" in exe.lower() else "chrome",
                                                            encoding="utf-8")
        except OSError:
            pass
    if not exe:
        print("No Chrome or Edge found. Install Google Chrome and run this again.")
        return
    print("A browser window opens (Job Hunter's own, separate from your normal browser).\n"
          "1. Sign in to LinkedIn there (tick 'Keep me signed in'). Instagram: open instagram.com in a new tab.\n"
          "2. When your LinkedIn feed shows, CLOSE that browser window.\n"
          "Job Hunter never sees your password.")
    proc = subprocess.Popen([exe, f"--user-data-dir={profile_dir.resolve()}", "--no-first-run",
                             "--no-default-browser-check", "https://www.linkedin.com/login"])
    started = time.time()
    proc.wait()
    if time.time() - started < 5:          # handed over to an already open window of this profile
        input("When you have signed in and closed the browser window, press Enter here.")
    print("Saved. The social reader uses this sign-in from now on.")


def run(cfg: dict, login: bool = False) -> dict:
    """Read the configured pages once. login=True: open LinkedIn and Instagram so you can sign in yourself."""
    from playwright.sync_api import sync_playwright

    from .autofill import _open_browser
    from .posts import POSTS_JS
    pages = list(cfg.get("pages") or DEFAULT_PAGES)
    scrolls = max(1, min(int(cfg.get("scrolls", 4)), 8))
    report = {"pages": 0, "links": 0, "companies_added": 0, "new_sites": 0, "stopped": ""}
    if login:
        sign_in()
        return report
    with sync_playwright() as pw:
        browser, page = _open_browser(pw, headless=False, profile=PROFILE)
        try:
            if login:
                page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
                print("Sign in to LinkedIn in this window (and Instagram in a new tab: instagram.com), "
                      "then come back here and press Enter. Job Hunter never sees your password.")
                input()
                return report
            for url in pages[: int(cfg.get("max_pages_per_run", 3))]:
                page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                _pause(4, 9)
                if BLOCKED.search(page.url) or BLOCKED.search(page.inner_text("body")[:3000]):
                    report["stopped"] = f"sign-in or security check on {urlparse(url).hostname}: open it yourself"
                    log.warning("Social reader stopped: %s", report["stopped"])
                    break
                links: list[str] = []
                text = ""
                posts: dict[str, dict] = {}
                for _ in range(scrolls):
                    page.mouse.wheel(0, random.randint(900, 1600))
                    _pause(3, 8)
                    links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
                    text = page.inner_text("body")
                    if "linkedin.com" in url:
                        try:
                            for post in page.evaluate(POSTS_JS):
                                posts[post["urn"]] = post
                        except Exception as exc:
                            log.debug("Could not read posts: %s", exc)
                found = job_links(links, text)
                added, new = save_finds(found, url)
                report["pages"] += 1
                report["links"] += len(found)
                report["companies_added"] += added
                report["new_sites"] += new
                if posts:
                    from .posts import save as save_posts
                    counts = save_posts(list(posts.values()), cfg.get("_titles") or [], cfg.get("_region") or "germany")
                    report["post_jobs"] = report.get("post_jobs", 0) + counts["jobs"]
                    report["fake_posts"] = report.get("fake_posts", 0) + counts["fake"]
                _pause(20, 60)                                   # long gap between pages, like a person
        finally:
            try:
                browser.close()
            except Exception:
                pass
    log.info("Social reader: %d pages, %d job links, %d careers pages added, %d new job sites, %d jobs from "
             "hiring posts (%d fake posts skipped)", report["pages"], report["links"], report["companies_added"],
             report["new_sites"], report.get("post_jobs", 0), report.get("fake_posts", 0))
    return report
