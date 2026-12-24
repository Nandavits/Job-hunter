"""Check every open job before it counts as Open: read the full ad, fit-check it, and drop duplicates.

For each open job of one user:
  1. duplicates - already applied to (by you, Muse or Pocket, also a repost or the same role on another site),
     or the same role at the same company is open twice: the copy with the most ad text stays, the others are
     skipped as "duplicate".
  2. a job with only a snippet (job-alert email, job search API): the full ad is read from its page when the
     site allows it (never englishjobs/Jooble/Adzuna redirects, never Glassdoor), else the same job is looked
     up on the company's own careers platform (Greenhouse, Personio, Lever, ...).
  3. the fit check reads the full ad: missing required skill, German above your limit (B2) or too many years
     -> skipped; all required skills yes -> stays open (never skipped for that).
  4. an ad that could not be read stays out of "Open" (shown under "Not checked yet") and is tried again after
     two days.

Runs as a background task ("adcheck") after each scoring round, in batches of BATCH jobs.
"""
from __future__ import annotations

import logging
import time
from datetime import date

from sqlalchemy import and_, select, update

from .schema import ai_checks, matches, postings, secrets_table

log = logging.getLogger("jobhunter")
OPEN = ("new", "prepared")
BATCH = 30
UNREADABLE = "ad not readable"
from .fitcheck import NEEDS_READING        # excluded_reason of an OPEN job whose ad needs the user's login to read
RETRY_DAYS = 2
AD_MIN = 300
JUNK_COMPANY = ("deine suchergebnisse", "your search results", "?")
# links that only lead to a sign-in or a search page, never the ad itself (Instahyre, hirist, mail redirects)
import re as _re
NO_DIRECT = _re.compile(r"instahyre\.com|hirist\.com|sparkpostmail|postoffice\.|jobmailer\.", _re.I)
NO_REQUIREMENTS = "none of the required skills · All required skills: yes"   # a check of a page that was no ad


def _short(text: str) -> bool:
    return len(text or "") <= 200


def tried_recently(reason: str) -> bool:
    """'ad not readable (tried 2026-12-14)' within RETRY_DAYS."""
    if not (reason or "").startswith(UNREADABLE):
        return False
    try:
        day = date.fromisoformat(reason.rsplit("tried ", 1)[1].strip(" )"))
    except (IndexError, ValueError):
        return False
    return (date.today() - day).days < RETRY_DAYS


def to_muse(engine) -> int:
    """Once: jobs skipped only because Pocket could not open their ad (sign-in pages) go back for Muse to read.
    Sites that do not allow reading (Glassdoor, Jooble, ...) stay skipped."""
    from ..collectors import NO_AUTO_READ
    moved = 0
    with engine.begin() as conn:
        rows = conn.execute(select(matches.c.user_id, matches.c.posting_uid, matches.c.excluded_reason, postings.c.url,
                                   postings.c.apply_url)
                            .join(postings, postings.c.uid == matches.c.posting_uid)
                            .where(and_(matches.c.status == "skipped", postings.c.closed.is_(False),
                                        matches.c.excluded_reason.like(COULD_NOT_READ + "%")))).mappings().all()
        for r in rows:
            url = r["apply_url"] or r["url"] or ""
            if "does not allow" in (r["excluded_reason"] or "") or not url or NO_AUTO_READ.search(url) \
                    or "glassdoor." in url:
                continue
            conn.execute(update(matches).where(and_(matches.c.user_id == r["user_id"],
                                                    matches.c.posting_uid == r["posting_uid"]))
                         .values(status="new", excluded_reason=NEEDS_READING + r["excluded_reason"][len(COULD_NOT_READ):]))
            moved += 1
    return moved


def undo_wrong_ai_skips(engine) -> int:
    """Once: 'no requirements found' (the page read was not the ad) goes to Muse to read; 'not eligible' only
    because of office days / hybrid in Germany is checked again (free: the AI's reading is reused)."""
    from ..aicheck import OFFICE_ONLY
    n = 0
    with engine.begin() as conn:
        rows = conn.execute(select(matches.c.user_id, matches.c.posting_uid, matches.c.excluded_reason)
                            .join(postings, postings.c.uid == matches.c.posting_uid)
                            .where(and_(matches.c.status == "skipped", postings.c.closed.is_(False),
                                        matches.c.excluded_reason.like("AI check: %")))).all()
        for uid, puid, why in rows:
            values = None
            if why.startswith("AI check: no requirements found"):
                values = {"status": "new", "ai_summary": "",
                          "excluded_reason": NEEDS_READING + " (the page Job Hunter read was not the job ad)"}
            elif why.startswith("AI check: not eligible - "):
                items = [x.strip() for x in why[len("AI check: not eligible - "):].split(",") if x.strip()]
                if items and all(OFFICE_ONLY.search(x) for x in items):
                    values = {"status": "new", "excluded_reason": ""}
            if values:
                conn.execute(update(matches).where(and_(matches.c.user_id == uid, matches.c.posting_uid == puid))
                             .values(**values))
                n += 1
    return n


def drop_search_pages(engine) -> int:
    """Once: open 'jobs' that are really search-result pages from alert emails are skipped with that reason."""
    from ..collectors.email_alerts import not_a_job
    from ..models import Job
    n = 0
    with engine.begin() as conn:
        rows = conn.execute(select(matches.c.user_id, matches.c.posting_uid, postings.c.title, postings.c.company,
                                   postings.c.url)
                            .join(postings, postings.c.uid == matches.c.posting_uid)
                            .where(matches.c.status == "new")).mappings().all()
        for r in rows:
            if not_a_job(Job(source="email", external_id="x", company=r["company"] or "", title=r["title"] or "",
                             url=r["url"] or "")):
                conn.execute(update(matches).where(and_(matches.c.user_id == r["user_id"],
                                                        matches.c.posting_uid == r["posting_uid"]))
                             .values(status="skipped", excluded_reason="not a job ad (a page of search results)"))
                n += 1
    return n


def low_scores_to_check(engine, days: int = 14) -> int:
    """Once: recent jobs skipped only for a low keyword score, never read by the AI, go back to be read and checked
    (users with an AI key). After that the AI's decision is final."""
    import time as _t
    moved = 0
    with engine.begin() as conn:
        with_key = {r[0] for r in conn.execute(select(secrets_table.c.user_id).where(secrets_table.c.name == "ai_key"))}
        rows = conn.execute(select(matches.c.user_id, matches.c.posting_uid)
                            .join(postings, postings.c.uid == matches.c.posting_uid)
                            .outerjoin(ai_checks, and_(ai_checks.c.user_id == matches.c.user_id,
                                                       ai_checks.c.posting_uid == matches.c.posting_uid))
                            .where(and_(matches.c.status == "skipped", postings.c.closed.is_(False),
                                        matches.c.excluded_reason.like("low match score%"),
                                        ai_checks.c.posting_uid.is_(None),
                                        postings.c.collected_at >= _t.time() - days * 86400))).all()
        for uid, puid in rows:
            if uid in with_key:
                conn.execute(update(matches).where(and_(matches.c.user_id == uid, matches.c.posting_uid == puid))
                             .values(status="new", excluded_reason=""))
                moved += 1
    return moved


def _open_rows(engine, user_id: str) -> list[dict]:
    m, p = matches.c, postings.c
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(m.posting_uid, m.status, m.score, m.excluded_reason, m.cv_key, p.title, p.company, p.location,
                   p.url, p.apply_url, p.description, p.collected_at)
            .join(postings, p.uid == m.posting_uid)
            .where(and_(m.user_id == user_id, m.status.in_(OPEN), p.closed.is_(False)))).mappings()]


def _skip(engine, user_id: str, posting_uid: str, why: str) -> None:
    with engine.begin() as conn:
        conn.execute(update(matches).where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))
                     .values(status="skipped", excluded_reason=why[:300]))


def _mark(engine, user_id: str, posting_uid: str, reason: str) -> None:
    with engine.begin() as conn:
        conn.execute(update(matches).where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))
                     .values(excluded_reason=reason[:300]))


def drop_duplicates(engine, user_id: str, rows: list[dict]) -> list[str]:
    """Skip open jobs that were already applied to, or that are the same role at the same company as another
    open job (the copy with the most ad text stays). Returns the skipped posting ids."""
    from .autoapply import _norm_title, applied_before, clean_title_company, norm_company, same_job
    gone = []
    with engine.connect() as conn:
        for r in rows:
            title, company = clean_title_company(r["title"], r["company"])
            why = applied_before(conn, user_id, title, company, r["posting_uid"])
            if why:
                _skip(engine, user_id, r["posting_uid"], f"duplicate: {why}")
                gone.append(r["posting_uid"])
    groups: list[list[dict]] = []
    for r in rows:
        if r["posting_uid"] in gone:
            continue
        title, company = clean_title_company(r["title"], r["company"])
        key = norm_company(company)
        if not key or any(j in (company or "").lower() for j in JUNK_COMPANY) or not _norm_title(title):
            continue
        r["_t"], r["_c"] = title, key
        for g in groups:
            if g[0]["_c"] == key and same_job(g[0]["_t"], title) >= 0.9:
                g.append(r)
                break
        else:
            groups.append([r])
    for g in groups:
        if len(g) < 2:
            continue
        g.sort(key=lambda r: (len(r["description"] or ""), bool(r["cv_key"]), r["status"] == "prepared",
                              r["score"] or 0, r["collected_at"] or 0), reverse=True)
        keep = g[0]
        for r in g[1:]:
            _skip(engine, user_id, r["posting_uid"],
                  f"duplicate: same job as {keep['posting_uid'][:10]} ({keep['title'][:60]})")
            gone.append(r["posting_uid"])
    return gone


def read_ad(session, row: dict, lookup=None) -> str:
    """The full ad text of a job, or '': its own page when allowed, else the company's careers platform."""
    from ..collectors import description_for
    from ..models import looks_like_ad
    from .autoapply import clean_title_company
    title, company = clean_title_company(row.get("title") or "", row.get("company") or "")
    row = {**row, "title": title, "company": company}
    for url in dict.fromkeys(u for u in (row.get("apply_url"), row.get("url")) if u):
        if "glassdoor." in url or NO_DIRECT.search(url):
            continue
        try:
            text = description_for(session, url)
        except Exception as exc:
            log.debug("Ad page %s not read: %s", url, exc)
            text = ""
        if looks_like_ad(text, title):
            return text
    if lookup is None:
        from .autoapply import company_page

        def lookup(r):
            return company_page(session, r["title"], r["company"], r.get("location") or "")
    try:
        found = lookup(row) or {}
    except Exception as exc:
        log.info("Company page lookup failed for %s: %s", row.get("company"), exc)
        found = {}
    text = found.get("description") or ""
    return text if looks_like_ad(text, title) else ""


def repair_bad_reads(engine, user_id: str) -> int:
    """Open jobs whose 'ad' was a search list or an empty page (the fit check then found no requirements at all):
    forget that text and its check, so they wait under 'Not checked yet' again."""
    from sqlalchemy import delete
    from ..models import looks_like_ad
    from .schema import ai_checks
    m, p = matches.c, postings.c
    with engine.connect() as conn:
        rows = conn.execute(select(m.posting_uid, p.title, p.description, m.ai_summary)
                            .join(postings, p.uid == m.posting_uid)
                            .where(and_(m.user_id == user_id, m.status.in_(OPEN)))).all()
    bad = [r for r in rows if not _short(r.description) and NO_REQUIREMENTS in (r.ai_summary or "")
           and not looks_like_ad(r.description, r.title)]          # proof: the check found nothing to check
    for r in bad:
        with engine.begin() as conn:
            conn.execute(update(postings).where(postings.c.uid == r.posting_uid).values(description=""))
            conn.execute(delete(ai_checks).where(and_(ai_checks.c.user_id == user_id,
                                                      ai_checks.c.posting_uid == r.posting_uid)))
            conn.execute(update(matches).where(and_(m.user_id == user_id, m.posting_uid == r.posting_uid))
                         .values(ai_summary="", excluded_reason=f"{UNREADABLE} (tried {date.today().isoformat()})"))
    if bad:
        log.info("Repaired %d open jobs of %s whose 'ad' was not the job ad", len(bad), user_id)
    return len(bad)


def check_open(engine, box, user_id: str, *, session=None, lookup=None, client=None, limit: int = BATCH,
               save=None) -> dict:
    """One batch for one user. Returns counts; 'more' > 0 when another batch is needed."""
    from ..models import is_snippet
    from .fitcheck import reads_ads, run_fitcheck, save_ad_text
    save = save or (lambda uid, text: save_ad_text(engine, box, user_id, uid, text, client=client))
    reader = reads_ads(engine, user_id)            # then a job with half an ad waits, so its whole ad is looked for first
    repaired = repair_bad_reads(engine, user_id)
    rows = _open_rows(engine, user_id)
    out = {"repaired": repaired, "open_before": len(rows), "duplicates": 0, "ads_read": 0, "skipped_after_check": 0,
           "kept_open": 0, "not_readable": 0, "more": 0}
    out["duplicates"] = len(drop_duplicates(engine, user_id, rows))
    rows = _open_rows(engine, user_id)
    todo = [r for r in rows if (_short(r["description"]) or (reader and r["status"] == "new"
                                                             and is_snippet(r["description"]))) and not tried_recently(r["excluded_reason"] or "")
            and not (r["excluded_reason"] or "").startswith(NEEDS_READING)]           # waiting for Muse
    out["more"] = max(0, len(todo) - limit)
    if todo and session is None:
        from ..collectors.base import make_session
        session = make_session()
    for r in todo[:limit]:
        text = read_ad(session, r, lookup)
        if not text and not _short(r["description"]):      # half an ad: the fit check looks at that half first
            continue
        if not text:
            _mark(engine, user_id, r["posting_uid"], f"{UNREADABLE} (tried {date.today().isoformat()})")
            out["not_readable"] += 1
            continue
        out["ads_read"] += 1
        save(r["posting_uid"], text)
        time.sleep(0.2)
    # full ads that were never fit-checked (or read just now): the check decides
    try:
        run_fitcheck(engine, box, user_id, client=client)
    except Exception as exc:
        log.warning("Fit check after reading ads failed for %s: %s", user_id, exc)
    after = {r["posting_uid"]: r for r in _open_rows(engine, user_id)}
    read_now = [r["posting_uid"] for r in todo[:limit]]
    for uid in read_now:
        r = after.get(uid)
        if r is None:
            out["skipped_after_check"] += 1
        elif not _short(r["description"]):
            out["kept_open"] += 1
    out["for_pocket"] = len([r for r in after.values() if _short(r["description"])])
    out["open_after"] = len([r for r in after.values() if not _short(r["description"])])
    out["waiting_for_ad"] = len([r for r in after.values() if _short(r["description"])])
    log.info("Ad check for %s: %s", user_id, out)
    return out


# ------------------------------------------------------------------ a real browser reads what plain reading could not
# (it runs on the server worker that has a browser; it only reads ads, it never applies)
POCKET_TRIED = "Pocket tried"
COULD_NOT_READ = "ad could not be read"
BROWSER_LIMIT = 25


def read_with_browser(engine, box, user_id: str, *, browser=None, limit: int = BROWSER_LIMIT, client=None,
                      save=None, pause=None) -> dict:
    """Pocket opens the jobs whose ad could not be read plainly (job-alert links, LinkedIn, Indeed, ...) in its own
    browser, reads the ad and lets the fit check decide. A CAPTCHA, a sign-in or a blocked page: it stops there
    (never gets around it) and the job is skipped as 'ad could not be read' - you don't have to open anything."""
    from ..collectors import NO_AUTO_READ
    from ..models import looks_like_ad
    from .autoapply import LINKEDIN_JOB, clean_title_company, linkedin_ad_text, needs_human, resolve
    from .fitcheck import save_ad_text
    save = save or (lambda uid, text: save_ad_text(engine, box, user_id, uid, text, client=client))
    pause = pause or (lambda: time.sleep(2))
    rows = [r for r in _open_rows(engine, user_id) if _short(r["description"])
            and not (r.get("excluded_reason") or "").startswith(NEEDS_READING)]       # already waiting for Muse
    out = {"read": 0, "could_not_read": 0, "for_muse": 0, "more": max(0, len(rows) - limit)}
    if not rows:
        return out
    own_pw = None
    if browser is None:
        from playwright.sync_api import sync_playwright
        own_pw = sync_playwright().start()
        browser = own_pw.chromium.launch(headless=True)
    context = browser.new_context(locale="de-DE")
    try:
        for r in rows[:limit]:
            title, _company = clean_title_company(r["title"], r["company"])
            url = resolve(r.get("apply_url") or r.get("url") or "")
            text, why = "", ""
            if not url or NO_AUTO_READ.search(url) or "glassdoor." in url:
                why = "the site does not allow automatic reading"
            else:
                page = context.new_page()
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                    page.wait_for_timeout(2500)
                    why = needs_human(page)                   # CAPTCHA / sign-in: stop, never get around it
                    if not why:
                        text = linkedin_ad_text(page) if LINKEDIN_JOB.search(page.url or url) else \
                            page.inner_text("body", timeout=10_000)
                except Exception as exc:
                    why = f"page did not open ({type(exc).__name__})"
                finally:
                    page.close()
            if text and looks_like_ad(text, title):
                save(r["posting_uid"], text[:30000])
                out["read"] += 1
            elif not url or NO_AUTO_READ.search(url) or "glassdoor." in url:
                _skip(engine, user_id, r["posting_uid"],
                      f"{COULD_NOT_READ} ({why or 'the page was not the job ad'}; {POCKET_TRIED} {date.today().isoformat()})")
                out["could_not_read"] += 1
            else:                                         # sign-in page etc.: Muse reads it with the user's login
                _mark(engine, user_id, r["posting_uid"],
                      f"{NEEDS_READING} ({why or 'the page was not the job ad'}; {POCKET_TRIED} {date.today().isoformat()})")
                out["for_muse"] += 1
            pause()
    finally:
        context.close()
        if own_pw is not None:
            browser.close()
            own_pw.stop()
    log.info("Pocket read ads for %s: %s", user_id, out)
    return out
