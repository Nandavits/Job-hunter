"""Pocket applies by itself (the backup for Muse): open job -> full ad -> fit check -> tailored CV -> form -> Submit.

Runs on the server in its own worker (a headless browser), three times a day, only for people who switched it on
(Profile -> "Apply automatically"). Every attempt is written to apply_log and reported by email and on the
"Applications by Pocket" page.

Hard rules, in code (whatever a page or the AI says):
  * only jobs that pass the AI fit check from the FULL ad (required skills, years, German level);
  * only the tailored CV and letter Job Hunter made for that job, and only facts from the profile;
  * questions about gender, ethnicity, disability, religion, health … get "prefer not to say" or stay empty;
  * the ONLY consent box it ticks is "my data may be processed for this application"; never newsletters,
    marketing, talent pools, "other/future positions" or "keep my data longer";
  * a CAPTCHA, a sign-in / new account, or a password field: it stops and reports the job as blocked;
  * job-board links (LinkedIn, StepStone, Indeed, …) and links whose site forbids automated reading are not
    opened here: they are reported as "needs the company's own page" (handled by the LinkedIn step);
  * a required question it cannot answer from your facts: the form is not sent, the question is reported.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from sqlalchemy import and_, func, insert, select, update

from .schema import ai_checks, apply_log, matches, now, postings, profiles, secrets_table, users

log = logging.getLogger("jobhunter")

OPEN = ("new", "prepared")
RUN_MINUTES = int(os.environ.get("MULTI_APPLY_MINUTES", "75"))      # one run stops after this (next run continues)
PAUSE_SECONDS = (20, 45)                                             # between applications: a calm pace

JOB_BOARDS = re.compile(r"linkedin\.com|indeed\.|stepstone\.|xing\.com|glassdoor\.|naukri\.com|instahyre\.com|"
                        r"monster\.|jobware\.|germantechjobs\.|talentportal\.|spmailtechnolo\.com|"
                        r"hirist\.|foundit\.|shine\.com|jooble\.|adzuna\.|englishjobs\.de|arbeitsagentur\.de|kimeta\.|"
                        r"jobs\.de/|meinestadt\.|stellenanzeigen\.de|jobvector\.|absolventa\.", re.I)
CONFIRM = re.compile(
    r"thank(s| you)\b[^.\n]{0,60}(appl|interest|submission|bewerb)|application (has been |was |is )?(received|submitted|"
    r"sent|complete)|we('ve| have) received your application|successfully (applied|submitted)|"
    r"vielen dank (für|fuer) (ihre|deine|die) bewerbung|danke für (ihre|deine) bewerbung|"
    r"bewerbung (ist |wurde )?(erfolgreich )?(eingegangen|erhalten|übermittelt|versendet|abgeschickt|eingereicht)|"
    r"erfolgreich (übermittelt|versendet|abgeschickt|eingereicht)", re.I)
CAPTCHA_SELECTORS = ("iframe[src*='recaptcha'][title*='challenge' i]", "iframe[title*='reCAPTCHA' i]:not([title*='invisible' i])",
                     "iframe[src*='hcaptcha']", "iframe[src*='challenges.cloudflare.com']", "#px-captcha",
                     ".g-recaptcha:not([data-size='invisible'])", "[class*='captcha' i]:not([style*='display: none'])")
HUMAN_CHECK = re.compile(r"verify (that )?you('re| are) (a )?human|i'?m not a robot|ich bin kein roboter|"
                         r"press (and|&) hold|unusual traffic|are you a robot", re.I)
SIGN_IN = re.compile(r"sign in to apply|log ?in to apply|create (an )?account|konto (erstellen|anlegen)|"
                     r"registrieren sie sich|please (sign|log) in|zum bewerben anmelden", re.I)
SUBMIT_BUTTON = re.compile(r"^\s*(submit( (my |your )?application)?|send( (my |your )?application)?|apply( now)?|"
                           r"bewerbung (absenden|abschicken|senden|einreichen)|absenden|abschicken|jetzt bewerben|"
                           r"bewerben|senden|einreichen|complete application|finish( application)?)\s*[»>→!]*\s*$", re.I)
CONSENT_OK = re.compile(r"privacy|datenschutz|data protection|personal data|personenbezogen|verarbeitung|process(ing|ed)? "
                        r"(of )?my (personal )?data|einwillig|consent|daten(schutz)?erkl", re.I)
CONSENT_NEVER = re.compile(r"newsletter|marketing|talent ?(pool|community|network)|talentpool|future (positions|"
                           r"opportunit|vacanc|roles|jobs)|other (positions|vacanc|jobs|roles|openings)|similar (jobs|"
                           r"positions|roles)|weitere (stellen|positionen|vakanzen)|zukünftige|künftige|keep my "
                           r"(data|application|cv)|aufbewahr|longer (than|period)|länger|\d+ (months|monate)|"
                           r"job alerts?|partner|third[- ]part|dritte|weitergabe|share my", re.I)


# ------------------------------------------------------------------------------------------- page checks
def needs_human(page) -> str:
    """'' or why a person must take over: a CAPTCHA or "are you human" check, or a sign-in / new account."""
    for sel in CAPTCHA_SELECTORS:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                return "CAPTCHA / human check"
        except Exception:
            continue
    try:
        text = page.inner_text("body", timeout=5000)[:20000]
    except Exception:
        text = ""
    if HUMAN_CHECK.search(text):
        return "CAPTCHA / human check"
    try:
        if page.locator("input[type=password]").first.is_visible():
            return "needs a sign-in or a new account (password field)"
    except Exception:
        pass
    if SIGN_IN.search(text) and not _form_present(page):
        return "needs a sign-in or a new account"
    return ""


def _form_present(page) -> bool:
    try:
        return page.locator("input[type=file], input[type=email], input[autocomplete=given-name], "
                            "input[name*=first i], input[name*=mail i]").count() > 0
    except Exception:
        return False


VERIFY = re.compile(r"verification code|security (check|code|verification)|enter the code|two[- ]step|2fa|one[- ]time "
                    r"(code|password)|bestätigungscode|sicherheitscode|code (eingeben|sent)|checkpoint|confirm (it'?s|"
                    r"that it'?s) you|let'?s do a quick security check", re.I)
LOGIN_BUTTON = re.compile(r"^\s*(sign ?in|log ?in|anmelden|einloggen|continue|weiter|next|submit|login)\s*$", re.I)
USER_FIELD = ("input[type=email]:visible, input[autocomplete=username]:visible, input[name*=user i]:visible, "
              "input[id*=user i]:visible, input[name*=mail i]:visible, input[id*=mail i]:visible, "
              "input[name=session_key]:visible, input[name*=login i]:visible")


def _click_login_button(page) -> bool:
    for loc in (page.locator("button[type=submit]:visible, input[type=submit]:visible"),
                page.get_by_role("button", name=LOGIN_BUTTON)):
        try:
            if loc.count():
                loc.first.click(timeout=5000)
                return True
        except Exception:
            continue
    return False


def sign_in(page, creds: dict) -> str:
    """Sign in with a saved login on the page that asks for it. '' when signed in, else why not.
    Handles 'email first, then password' forms. Never touches a verification code or CAPTCHA."""
    for _ in range(3):
        try:
            user = page.locator(USER_FIELD).first
            if user.count() and not user.input_value(timeout=2000):
                user.fill(creds["username"], timeout=5000)
            pw = page.locator("input[type=password]:visible").first
            if pw.count():
                pw.fill(creds["password"], timeout=5000)
                _click_login_button(page)
                break
            if not _click_login_button(page):          # nothing to press: not a login form we understand
                return "the sign-in form was not understood"
        except Exception as exc:
            return f"sign-in did not work ({str(exc).splitlines()[0][:80]})"
        page.wait_for_timeout(2500)
    page.wait_for_timeout(4000)
    try:
        text = page.inner_text("body", timeout=5000)[:20000]
    except Exception:
        text = ""
    if VERIFY.search(text) or "/checkpoint" in (page.url or ""):
        return "the site asks for a verification code (please sign in once yourself)"
    if needs_human(page).startswith("CAPTCHA"):
        return "CAPTCHA at sign-in"
    try:
        if page.locator("input[type=password]:visible").count():
            return "sign-in failed: please check the saved login on the Logins page"
    except Exception:
        pass
    return ""


def confirmed(page) -> bool:
    try:
        text = page.inner_text("body", timeout=8000)[:30000]
    except Exception:
        text = ""
    url = (page.url or "").lower()
    return bool(CONFIRM.search(text) or re.search(r"/(thank[-_]?you|thanks|confirmation|success|danke)\b", url))


def tick_privacy_consent(page) -> tuple[list[str], list[str]]:
    """Ticks required 'process my data for this application' boxes. Returns (ticked, left): `left` are required
    boxes it may not tick (anything else: talent pool, marketing, other agreements)."""
    found = page.evaluate(r"""() => {
      const shown = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const out = [];
      const boxes = [...document.querySelectorAll('input[type=checkbox], [role=checkbox]')];
      boxes.forEach((e, i) => {
        const lab = (e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`)) || e.closest('label')
                  || e.closest('[class*=field i], [class*=consent i], [class*=checkbox i], fieldset, div');
        const text = ((lab && lab.innerText) || e.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
        const required = e.required || e.getAttribute('aria-required') === 'true' || /\*\s*$|\*\s/.test(text);
        const checked = e.checked || e.getAttribute('aria-checked') === 'true';
        e.setAttribute('data-jh-box', String(i));
        if ((shown(e) || (lab && shown(lab))) && required && !checked) out.push({i, text: text.slice(0, 300)});
      });
      return out;
    }""")
    ticked, left = [], []
    for box in found:
        text = box["text"]
        if CONSENT_OK.search(text) and not CONSENT_NEVER.search(text):
            el = page.locator(f'[data-jh-box="{box["i"]}"]').first
            try:
                try:
                    el.check(timeout=4000)
                except Exception:
                    el.click(timeout=4000, force=True)
                ticked.append(text[:120])
            except Exception:
                left.append(text[:120])
        else:
            left.append(text[:120])
    return ticked, left


REQUIRED_MARK = re.compile(r"\*|\((required|pflicht\w*|erforderlich)\)|\brequired\b|pflichtfeld", re.I)
PLACEHOLDER_VALUE = re.compile(r"^\s*(select|choose|please|bitte|--|—|-|\.\.\.)", re.I)


def empty_required(page) -> list[str]:
    """Required fields still empty: marked required in the page, or with '*' / '(required)' in the label (Personio
    and many others only mark it there). Checkboxes are handled by tick_privacy_consent."""
    from ..apply_agent import snapshot
    try:
        snap = snapshot(page)
    except Exception:
        return []
    out = []
    for f in snap.get("fields", []):
        if f["kind"] == "checkbox":
            continue
        label = f.get("label", "")
        required = f.get("required") or REQUIRED_MARK.search(label)
        value = (f.get("value") or "").strip()
        empty = not value or (f["kind"] == "select" and PLACEHOLDER_VALUE.match(value))
        if required and empty:
            out.append(re.sub(r"\s*\*?\s*\((required|pflicht\w*)\)|\*", "", label, flags=re.I).strip()[:80]
                       or "(a required field)")
    return out


def find_submit(page, enabled: bool = True):
    """The form's final send button (visible; enabled unless enabled=False), or None."""
    candidates = page.locator("button, input[type=submit], [role=button]")
    best = None
    for i in range(min(candidates.count(), 80)):
        el = candidates.nth(i)
        try:
            if not el.is_visible() or (enabled and not el.is_enabled()):
                continue
            tag = el.evaluate("e => e.tagName")
            text = (el.inner_text(timeout=1500) if tag != "INPUT" else el.get_attribute("value")) or \
                el.get_attribute("aria-label") or ""
        except Exception:
            continue
        if SUBMIT_BUTTON.search(text.strip()):
            kind = (el.get_attribute("type") or "").lower()
            if kind == "submit":
                return el
            best = best or el
    return best


# ------------------------------------------------------------------------------------------- one application
def _ask_later(questions: list[str], job: dict) -> None:
    """Keep each question the form asked for the Questions page (answered once, used for every form)."""
    from ..formfill_ai import ask_later
    for q in questions:
        q = (q or "").strip(" *:")
        if 3 <= len(q) <= 200 and not q.startswith("(unlabelled"):
            try:
                ask_later(q, [], job)
            except Exception:
                pass


def apply_on_page(page, job: dict, profile: dict, docs: dict, *, submit: bool = True, login=None) -> dict:
    """The job ad is open in `page`. Returns {"outcome", "detail", "page"}; outcome is applied, unconfirmed,
    blocked or error. Never gets around a CAPTCHA, a sign-in or a question it cannot answer."""
    from ..autofill import FillReport, fill_page, manual_only, open_application_form
    report = FillReport()
    why = needs_human(page)
    if why:
        return {"outcome": "blocked", "detail": why, "page": page}
    page = open_application_form(page, report)
    why = needs_human(page)
    if why.startswith("needs a sign-in") and login:
        why = login(page) or needs_human(page)
        if not why and not _form_present(page):
            page = open_application_form(page, report)
    if why:
        return {"outcome": "blocked", "detail": why, "page": page}
    if manual_only(page.url):
        return {"outcome": "blocked", "detail": "site does not allow automated browsers (Workday / SuccessFactors)",
                "page": page}
    why = needs_human(page)
    if why:
        return {"outcome": "blocked", "detail": why, "page": page}
    if not _form_present(page):
        return {"outcome": "blocked", "detail": "no application form found on the page", "page": page}
    fill_page(page, job, profile, docs, [], report)
    ticked, left = tick_privacy_consent(page)
    if left:
        return {"outcome": "blocked", "detail": "needs your OK for: " + " | ".join(left[:3]), "page": page}
    missing = empty_required(page)
    open_questions = [q for q in report.needs_you if "tick yourself" not in q and "upload yourself" not in q]
    if missing or open_questions:
        items = list(dict.fromkeys(missing + [q.split(" (")[0] for q in open_questions]))[:5]
        _ask_later(items, job)
        return {"outcome": "blocked", "detail": "needs your answer: " + " | ".join(items), "page": page}
    why = needs_human(page)
    if why:
        return {"outcome": "blocked", "detail": why, "page": page}
    button = find_submit(page)
    if button is None:
        if find_submit(page, enabled=False) is not None:          # greyed out: the form is not complete
            missing = empty_required(page)
            _ask_later(missing[:5], job)
            return {"outcome": "blocked", "detail": "needs your answer: " + (" | ".join(missing[:5]) or
                    "the form is not complete (its send button stays grey)"), "page": page}
        return {"outcome": "blocked", "detail": "could not find the form's send button", "page": page}
    if not submit:
        return {"outcome": "ready", "detail": "filled, not sent (test)", "page": page}
    try:
        button.click(timeout=10_000)
    except Exception as exc:
        return {"outcome": "error", "detail": f"send button did not work ({str(exc).splitlines()[0][:100]})", "page": page}
    for _ in range(8):                                # sites answer in 1-15 seconds
        page.wait_for_timeout(2000)
        if confirmed(page):
            done = f"sent; filled {len(report.filled)} fields, uploaded {len(report.uploaded)} files"
            if ticked:
                done += f"; agreed: {ticked[0][:80]}"
            return {"outcome": "applied", "detail": done, "page": page}
    why = needs_human(page)
    if why:
        return {"outcome": "blocked", "detail": why + " (after pressing send)", "page": page}
    errors = empty_required(page)
    try:
        alerts = page.locator("[role=alert], [class*=error i]:visible").all_inner_texts()[:3]
    except Exception:
        alerts = []
    if errors or any(a.strip() for a in alerts):
        return {"outcome": "blocked", "detail": "the site did not accept the form: " +
                " | ".join([a.strip()[:80] for a in alerts if a.strip()] + errors)[:300], "page": page}
    return {"outcome": "unconfirmed", "detail": "sent, but the site showed no clear confirmation", "page": page}


# ------------------------------------------------------------------------------------------- LinkedIn Easy Apply
LINKEDIN_JOB = re.compile(r"https?://([\w.]*\.)?linkedin\.com/(comm/)?jobs/view/(\d+)", re.I)
LI_NEXT = re.compile(r"^\s*(next|continue( to next step)?|review( your application)?|weiter|überprüfen|nächster schritt)\s*$", re.I)
LI_SUBMIT = re.compile(r"^\s*(submit application|bewerbung (senden|absenden|einreichen))\s*$", re.I)
LI_SENT = re.compile(r"application (was )?sent|your application was sent|application submitted|"
                     r"bewerbung (wurde )?(gesendet|übermittelt|eingereicht)", re.I)


def linkedin_ad_text(page) -> str:
    for sel in ("#job-details", ".jobs-description__content", ".jobs-box__html-content", ".description__text", "main"):
        try:
            loc = page.locator(sel).first
            if loc.count():
                text = loc.inner_text(timeout=4000)
                if len(text) > 300:
                    return text
        except Exception:
            continue
    try:
        return page.inner_text("body", timeout=5000)
    except Exception:
        return ""


def _untick_follow(page) -> None:
    """Never follow companies on LinkedIn (Nan's standing rule): untick 'Follow <company>' before sending."""
    try:
        boxes = page.locator("[role=dialog] input[type=checkbox]")
        for i in range(boxes.count()):
            box = boxes.nth(i)
            label = box.evaluate("e => ((e.labels && e.labels[0] && e.labels[0].innerText) || "
                                 "(e.closest('label') || {}).innerText || e.id || '')")
            if re.search(r"follow|folgen", label or "", re.I) and box.is_checked():
                try:
                    box.uncheck(timeout=3000)
                except Exception:
                    box.click(timeout=3000, force=True)
    except Exception:
        pass


def linkedin_apply(page, job: dict, profile: dict, docs: dict, *, submit: bool = True, login=None) -> dict:
    """LinkedIn job page (signed in). Easy Apply: walk the steps and send; plain Apply: the company's own form."""
    from ..autofill import FillReport, fill_page
    easy = page.get_by_role("button", name=re.compile(r"easy apply|einfach bewerben", re.I))
    try:
        has_easy = easy.count() and easy.first.is_visible()
    except Exception:
        has_easy = False
    if not has_easy:
        other = page.get_by_role("button", name=re.compile(r"^\s*apply\b|^\s*bewerben", re.I))
        try:
            if other.count() and other.first.is_visible():
                with page.context.expect_page(timeout=10_000) as tab:
                    other.first.click()
                company = tab.value
                company.wait_for_load_state("domcontentloaded", timeout=30_000)
                company.wait_for_timeout(2500)
                return apply_on_page(company, job, profile, docs, submit=submit, login=login)
        except Exception as exc:
            return {"outcome": "blocked", "detail": f"LinkedIn Apply did not open the company page ({str(exc)[:60]})",
                    "page": page}
        return {"outcome": "blocked", "detail": "no Apply button on LinkedIn (job closed?)", "page": page}
    easy.first.click(timeout=8000)
    page.wait_for_timeout(2500)
    report, seen = FillReport(), []
    for _ in range(10):
        dialog = page.locator("[role=dialog]").first
        fill_page(page, job, profile, docs, [], report)
        sub_btn = dialog.get_by_role("button", name=LI_SUBMIT)
        if sub_btn.count() and sub_btn.first.is_visible():
            missing = empty_required(page)
            if missing:
                return {"outcome": "blocked", "detail": "needs your answer: " + " | ".join(missing[:5]), "page": page}
            _untick_follow(page)
            if not submit:
                return {"outcome": "ready", "detail": "LinkedIn Easy Apply filled, not sent (test)", "page": page}
            sub_btn.first.click(timeout=8000)
            for _ in range(6):
                page.wait_for_timeout(2000)
                try:
                    if LI_SENT.search(page.inner_text("body", timeout=4000)[:30000]):
                        return {"outcome": "applied", "detail": f"sent with LinkedIn Easy Apply; filled "
                                f"{len(report.filled)} fields, uploaded {len(report.uploaded)} files", "page": page}
                except Exception:
                    pass
            return {"outcome": "unconfirmed", "detail": "Easy Apply sent, no confirmation seen", "page": page}
        nxt = dialog.get_by_role("button", name=LI_NEXT)
        if not (nxt.count() and nxt.first.is_visible()):
            return {"outcome": "blocked", "detail": "Easy Apply step not understood", "page": page}
        try:
            step = dialog.inner_text(timeout=3000)[:400]
        except Exception:
            step = ""
        if step in seen:                               # the same step again: a field it could not answer
            missing = empty_required(page)
            return {"outcome": "blocked", "detail": "needs your answer: " + (" | ".join(missing[:5]) or
                    "a question on LinkedIn Easy Apply"), "page": page}
        seen.append(step)
        nxt.first.click(timeout=8000)
        page.wait_for_timeout(2000)
    return {"outcome": "blocked", "detail": "Easy Apply has too many steps", "page": page}


def ensure_linkedin(context, page, creds: dict | None) -> str:
    """'' when signed in to LinkedIn (remembered session or saved login), else why not."""
    if any(c.get("name") == "li_at" for c in context.cookies("https://www.linkedin.com")):
        return ""
    if not creds:
        return f"{'needs your login for '}linkedin.com (add it on the Logins page)"
    page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(2000)
    return sign_in(page, creds)


# ------------------------------------------------------------------------------------------- the run
@contextmanager
def user_context(api_key: str, answers_dir: Path):
    """The form filler reads the AI key and saved answers from the environment / data folder (laptop design):
    point them at this user for the duration of their run (the apply worker runs one user at a time)."""
    from .. import config
    old_key, old_dir = os.environ.get("ANTHROPIC_API_KEY"), config.DATA_DIR
    os.environ["ANTHROPIC_API_KEY"] = api_key
    config.DATA_DIR = answers_dir
    try:
        yield
    finally:
        config.DATA_DIR = old_dir
        if old_key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = old_key


def _log(engine, user_id: str, posting_uid: str, outcome: str, detail: str, url: str = "", shot_key: str = "",
         test: bool = False) -> None:
    if test and not outcome.startswith("test"):          # a test run's findings never stop a real run
        outcome = f"test-{outcome}"[:16]
    with engine.begin() as conn:
        conn.execute(insert(apply_log).values(user_id=user_id, posting_uid=posting_uid, at=now(), outcome=outcome,
                                              detail=detail[:1000], url=(url or "")[:1000], shot_key=shot_key))


NEEDS_ANSWER = "needs your answer"


def candidates(engine, user_id: str, limit: int = 200, answered_at: float = 0) -> list[dict]:
    """Open jobs, newest first, that were not tried before (an error may be tried again once). A job that stopped
    only for a question is tried again (up to 3 times) when an answer was saved after that stop (`answered_at`)."""
    with engine.connect() as conn:
        tried = {}
        for uid, outcome, detail, at in conn.execute(select(apply_log.c.posting_uid, apply_log.c.outcome,
                                                            apply_log.c.detail, apply_log.c.at)
                                                     .where(apply_log.c.user_id == user_id)):
            if outcome == WORKING:
                continue
            if outcome == "blocked" and (detail or "").startswith(NEEDS_ANSWER) and at < answered_at:
                outcome = "waited"                        # answered since: may be tried again
            tried.setdefault(uid, []).append(outcome)
        m, p = matches.c, postings.c
        rows = conn.execute(select(m.posting_uid, m.status, m.cv_key, m.letter_key, m.ai_summary, m.score,
                                   p.title, p.company, p.location, p.url, p.apply_url, p.description, p.source)
                            .join(postings, p.uid == m.posting_uid)
                            .where(and_(m.user_id == user_id, m.status.in_(OPEN), p.closed.is_(False)))
                            .order_by(p.collected_at.desc(), m.score.desc()).limit(limit)).mappings().all()
    out = []
    for r in rows:
        past = tried.get(r["posting_uid"], [])
        if any(o not in ("error", "waited") and not o.startswith("test") for o in past) or past.count("error") >= 2 \
                or past.count("waited") >= 3:
            continue
        out.append(dict(r))
    return out


def resolve(url: str, session=None) -> str:
    """Follow e-mail tracking links to the real page (no page is opened when its site forbids it)."""
    from ..collectors import NO_AUTO_READ
    if not url or NO_AUTO_READ.search(url):
        return url
    if not re.search(r"click|track|redirect|/f/a/|/CL0/|utm_|email|mailer", url, re.I):
        return url
    try:
        import requests
        s = session or requests.Session()
        r = s.get(url, allow_redirects=True, timeout=20, headers={"User-Agent": "Mozilla/5.0 JobHunter"})
        return r.url or url
    except Exception:
        return url


HIRING = re.compile(r"^\s*(?P<company>.+?) is hiring (?:for )?an? (?P<title>.+?) role\b", re.I)
GENDER_TAG = re.compile(r"\((?:[mwfdxi]\s*/\s*)+[mwfdxi]\)|\(all genders?\)|\(gn\)|\*in\b|\*", re.I)


_LEGAL_END = re.compile(r"\b(?:gmbh|ag|se|kg|kgaa|mbh|llc|ltd|inc|e\.? ?v|ug|co)\.?$", re.I)
_NO_TOWN = re.compile(r"\b(?:group|gruppe|holding|company|gmbh|ag|se|kg|the)\b", re.I)


def _without_town(company: str) -> str:
    """'STI GmbH - München (Easily apply)' -> 'STI GmbH' (Indeed emails); 'MSA - The Safety Company' stays."""
    from ..inbox import PLACE
    head, dash, tail = company.rpartition(" - ")
    tail = re.sub(r"\s*\([^()]*\)?\s*$", "", tail).strip()
    if not dash or not head.strip() or not tail or _NO_TOWN.search(tail) or len(tail.split()) > 4:
        return company
    town = PLACE.match(tail) or re.match(r"(?:home ?office|deutschland|germany)\b", tail, re.I)
    return head.strip() if town or _LEGAL_END.search(head.strip()) else company


def clean_title_company(title: str, company: str) -> tuple[str, str]:
    """Alert-email titles: 'Ströer is hiring for a Performance Analyst (m/w/d) role. This is based on …'."""
    m = HIRING.search(title or "")
    if m:
        return m.group("title").strip(), m.group("company").strip()
    company = re.sub(r"^.*\((?P<c>[^()]+)\)\s*$", r"\g<c>", company or "") if "(" in (company or "") and \
        (title or "").lower() in (company or "").lower() else (company or "")
    return (title or "").strip(), _without_town(company.strip())


def _norm_title(text: str) -> str:
    text = GENDER_TAG.sub(" ", (text or "").lower())
    text = re.sub(r"\b(junior|jr|m|w|d|f|x|gn|all genders?)\b", " ", text)
    return re.sub(r"[^a-z0-9äöüß]+", " ", text).strip()


def same_job(a: str, b: str) -> float:
    import difflib
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


DONE = ("applied", "interview", "offer", "rejected")
COMPANY_FORM = re.compile(r"\b(gmbh|ag|se|kg|kgaa|mbh|co|inc|ltd|llc|plc|bv|nv|sa|sarl|group|gruppe|holding|"
                          r"deutschland|germany|europe|international|& co)\b|[^a-z0-9äöüß ]", re.I)
WORKING = "working"                       # apply_log outcome while Pocket is on a job (removed when it is done)
WORKING_FOR = 45 * 60                     # an older 'working' mark (a crashed run) no longer counts


def norm_company(name: str) -> str:
    return re.sub(r"\s+", " ", COMPANY_FORM.sub(" ", (name or "").lower())).strip()


def applied_before(conn, user_id: str, title: str, company: str, posting_uid: str = "", days: int = 180) -> str:
    """'' or why this job counts as already applied: this posting, or the same role at the same company (a repost,
    another job board, or recorded by Muse / by hand) - applied, interviewing, offered or rejected in `days`."""
    m, p = matches.c, postings.c
    if posting_uid:
        st = conn.execute(select(m.status).where(and_(m.user_id == user_id, m.posting_uid == posting_uid))).scalar()
        if st in DONE:
            return f"already {st} (this job)"
    want = norm_company(company)
    if not want:
        return ""
    since = date.fromordinal(date.today().toordinal() - days).isoformat()
    rows = conn.execute(select(p.title, p.company, m.status, m.applied_at, m.posting_uid)
                        .join(postings, p.uid == m.posting_uid)
                        .where(and_(m.user_id == user_id, m.status.in_(DONE), m.posting_uid != (posting_uid or "-"),
                                    func.coalesce(m.applied_at, "9999") >= since))).all()
    for r in rows:
        theirs = norm_company(r.company)
        if theirs and (theirs == want or (min(len(theirs), len(want)) >= 4 and (theirs in want or want in theirs))) \
                and same_job(r.title, title) >= 0.85:
            return f"already {r.status}{' on ' + r.applied_at if r.applied_at else ''}: {r.title} – {r.company}"
    return ""


def applying_now(conn, user_id: str, posting_uid: str) -> bool:
    """Is Pocket filling in this job's form right now? (Muse must not apply at the same time.)"""
    return conn.execute(select(apply_log.c.id).where(and_(
        apply_log.c.user_id == user_id, apply_log.c.posting_uid == posting_uid, apply_log.c.outcome == WORKING,
        apply_log.c.at >= now() - WORKING_FOR))).first() is not None


def _mark_working(engine, user_id: str, posting_uid: str) -> None:
    with engine.begin() as conn:
        conn.execute(insert(apply_log).values(user_id=user_id, posting_uid=posting_uid, at=now(), outcome=WORKING,
                                              detail="Pocket is applying now", url="", shot_key=""))


def _done_working(engine, user_id: str, posting_uid: str) -> None:
    from sqlalchemy import delete
    with engine.begin() as conn:
        conn.execute(delete(apply_log).where(and_(apply_log.c.user_id == user_id, apply_log.c.posting_uid == posting_uid,
                                                  apply_log.c.outcome == WORKING)))


def company_page(session, title: str, company: str, location: str = "", known: dict | None = None) -> dict | None:
    """The same job on the company's own careers platform (Greenhouse, Personio, Lever, Ashby, …), or None.
    Returns {"url", "description", "ats"}."""
    from .. import discovery
    from ..collectors.ats import FETCHERS
    title, company = clean_title_company(title, company)
    if not title or not company:
        return None
    folded = discovery._fold(company)
    entry = None
    for c in (known if known is not None else discovery.companies()).values():
        if isinstance(c, dict) and c.get("ats") and discovery._same_company(company, c.get("name", "")) and \
                discovery._fold(c.get("name", ""))[:4] == folded[:4]:
            entry = c
            break
    if entry is None:
        entry = discovery._probe_name(session, company)
    if not entry or entry.get("ats") not in FETCHERS:
        return None
    try:
        jobs = FETCHERS[entry["ats"]](session, {"name": company, **entry})
    except Exception as exc:
        log.info("Careers page of %s not readable: %s", company, exc)
        return None
    city = (location or "").split(",")[0].strip().lower()
    best, best_score = None, 0.0
    for j in jobs:
        score = same_job(title, j.title)
        if city and j.location and city not in (j.location or "").lower() and "remote" not in (j.location or "").lower():
            score -= 0.15
        if score > best_score:
            best, best_score = j, score
    if best is None or best_score < 0.85:
        return None
    return {"url": best.apply_url or best.url, "description": best.description or "", "ats": entry["ats"]}


def fits(engine, user_id: str, posting_uid: str) -> tuple[bool, str]:
    with engine.connect() as conn:
        row = conn.execute(select(matches.c.status, matches.c.ai_summary, matches.c.excluded_reason)
                           .where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))).first()
    if not row:
        return False, "job no longer in the list"
    if row.status not in OPEN:
        return False, f"fit check: {row.excluded_reason or row.status}"
    if "All required skills: yes" not in (row.ai_summary or ""):
        return False, ("fit check did not confirm all required skills" if row.ai_summary else
                       "fit check not done: the full ad could not be read (too short on the page, or the AI check "
                       "did not answer)")
    return True, ""


def _docs(files, row: dict, folder: Path) -> dict:
    docs = {}
    for key_name, prefix in (("cv_key", "cv"), ("letter_key", "letter")):
        key = row.get(key_name) or ""
        if not key:
            continue
        ext = key.rsplit(".", 1)[-1].lower()
        path = folder / f"{prefix}.{ext}" if prefix == "letter" else folder / key.rsplit("/", 1)[-1]
        path.write_bytes(files.get(key))
        docs[f"{prefix}_{'pdf' if ext == 'pdf' else 'docx'}"] = str(path)
    return docs


def run_autoapply(engine, files, box, user_id: str, *, browser=None, client=None, max_jobs: int | None = None,
                  submit: bool = True, pause=None, mail=None, lookup=None) -> dict:
    """One run for one person. `browser`: a Playwright browser (tests pass their own); `mail`: send(to, subject, body)."""
    from .fitcheck import run_fitcheck, save_ad_text
    from .tailoring import run_tailor
    with engine.connect() as conn:
        user = conn.execute(select(users).where(users.c.id == user_id)).mappings().first()
        prof = conn.execute(select(profiles).where(profiles.c.user_id == user_id)).mappings().first()
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).scalar()
    if not user or (submit and not user.get("autoapply")):
        return {"skipped": "automatic applying is off"}
    if not prof or not sealed:
        return {"skipped": "no profile or no AI key"}
    from .collect import user_settings
    profile = user_settings(prof["profile_yaml"], prof["config_yaml"]).profile
    api_key = box.open(sealed)
    started, summary = time.monotonic(), {"applied": [], "unconfirmed": [], "blocked": [], "skipped": [], "error": [],
                                          "test": []}
    if lookup is None:
        import requests
        session = requests.Session()
        session.headers["User-Agent"] = "Mozilla/5.0 (compatible; JobHunter)"

        def lookup(row):
            return company_page(session, row["title"], row["company"], row.get("location") or "")
    find_company_page = lookup
    pause = pause if pause is not None else (lambda: time.sleep(PAUSE_SECONDS[0] + (time.time() % 1) *
                                                                (PAUSE_SECONDS[1] - PAUSE_SECONDS[0])))
    own_pw = None
    if browser is None:
        from playwright.sync_api import sync_playwright
        own_pw = sync_playwright().start()
        browser = own_pw.chromium.launch(headless=True)
    answers_key = f"users/{user_id}/autoapply/form-answers.json"
    state_key = f"users/{user_id}/autoapply/session.sealed"
    from . import sitelogins
    state = None
    if files.exists(state_key):
        try:
            state = json.loads(box.open(files.get(state_key).decode()))
        except Exception:
            state = None
    context = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-US", storage_state=state)
    asked_logins: set[str] = set()

    def login(page) -> str:
        """'' when signed in; else why not (and the site goes on the Logins page)."""
        site = sitelogins.site_of(page.url)
        creds = sitelogins.get(engine, box, user_id, site)
        if not creds:
            asked_logins.add(site)
            return f"{sitelogins.NEEDS}{site} (add it on the Logins page)"
        return sign_in(page, creds)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if files.exists(answers_key):
            (tmp / "form-answers.json").write_bytes(files.get(answers_key))
        try:
            with user_context(api_key, tmp):
                from . import formanswers
                try:
                    formanswers.backfill_from_log(engine, files, user_id)
                    (tmp / "form-answers.json").write_bytes(files.get(answers_key)) if files.exists(answers_key) else None
                except Exception as exc:
                    log.info("Questions from earlier reports not added: %s", exc)
                jobs = candidates(engine, user_id, answered_at=formanswers.last_answered(files, user_id))
                for n, row in enumerate(jobs):
                    if max_jobs is not None and n >= max_jobs:
                        break
                    if time.monotonic() - started > RUN_MINUTES * 60:
                        break
                    if submit and not still_on(engine, user_id):           # Nan said "stop": end after this job
                        break
                    name = f"{row['title']} – {row['company']}"
                    with engine.connect() as conn:                # applied by you, Muse or Pocket since the list was made?
                        dup = applied_before(conn, user_id, row["title"], row["company"], row["posting_uid"])
                    if dup:
                        _log(engine, user_id, row["posting_uid"], "skipped", dup, row.get("url") or "", test=not submit)
                        summary["skipped"].append((name, dup))
                        continue
                    url = resolve(row.get("apply_url") or row.get("url") or "")
                    if not url or JOB_BOARDS.search(url):
                        found = None
                        try:
                            found = find_company_page(row)
                        except Exception as exc:
                            log.info("Company page lookup failed for %s: %s", name, exc)
                        if not found and LINKEDIN_JOB.search(url):
                            found = {"url": LINKEDIN_JOB.search(url).group(0), "description": "", "linkedin": True}
                        if not found:
                            _log(engine, user_id, row["posting_uid"], "blocked",
                                 "job-board link: the job was not found on the company's own careers page", url,
                                 test=not submit)
                            summary["blocked"].append((name, "job-board link: not found on the company's own page"))
                            continue
                        url = found["url"]
                        row["linkedin"] = bool(found.get("linkedin"))
                        if len(row.get("description") or "") <= 200 and len(found.get("description") or "") > 300:
                            save_ad_text(engine, box, user_id, row["posting_uid"], found["description"], client=client)
                            row["description"] = found["description"]
                    page = context.new_page()
                    if submit:
                        _mark_working(engine, user_id, row["posting_uid"])   # Job Hunter shows: Pocket is applying now
                    try:
                        if row.get("linkedin"):
                            why = ensure_linkedin(context, page, sitelogins.get(engine, box, user_id, "linkedin.com"))
                            if why:
                                if why.startswith(sitelogins.NEEDS):
                                    asked_logins.add("linkedin.com")
                                _log(engine, user_id, row["posting_uid"], "blocked", why, url, test=not submit)
                                summary["blocked"].append((name, why))
                                continue
                        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                        page.wait_for_timeout(2500)
                        wall = needs_human(page)              # a CAPTCHA or sign-in first: no AI cost spent
                        if wall.startswith("needs a sign-in"):
                            wall = login(page) or needs_human(page)
                        if wall:
                            _log(engine, user_id, row["posting_uid"], "blocked", wall, page.url or url, test=not submit)
                            summary["blocked"].append((name, wall))
                            continue
                        # 1) the full ad, so the fit check reads the real requirements
                        if len(row.get("description") or "") <= 200:
                            try:
                                text = linkedin_ad_text(page) if row.get("linkedin") else \
                                    page.inner_text("body", timeout=10_000)
                            except Exception:
                                text = ""
                            save_ad_text(engine, box, user_id, row["posting_uid"], text, client=client)
                        else:
                            with engine.connect() as conn:
                                checked = conn.execute(select(ai_checks.c.posting_uid).where(and_(
                                    ai_checks.c.user_id == user_id, ai_checks.c.posting_uid == row["posting_uid"]))).first()
                            if not checked:
                                run_fitcheck(engine, box, user_id, client=client, only=row["posting_uid"])
                        ok, why = fits(engine, user_id, row["posting_uid"])
                        if not ok:
                            _log(engine, user_id, row["posting_uid"], "skipped", why, url, test=not submit)
                            summary["skipped"].append((name, why))
                            continue
                        # 2) the tailored CV + letter (made now, only for a job that fits)
                        if not row.get("cv_key"):
                            run_tailor(engine, files, box, user_id, row["posting_uid"])
                            with engine.connect() as conn:
                                keys = conn.execute(select(matches.c.cv_key, matches.c.letter_key).where(and_(
                                    matches.c.user_id == user_id, matches.c.posting_uid == row["posting_uid"]))).first()
                            row.update(cv_key=keys.cv_key if keys else "", letter_key=keys.letter_key if keys else "")
                        if not row.get("cv_key"):
                            _log(engine, user_id, row["posting_uid"], "error", "the tailored CV could not be made", url, test=not submit)
                            summary["error"].append((name, "the tailored CV could not be made"))
                            continue
                        folder = tmp / row["posting_uid"]
                        folder.mkdir(exist_ok=True)
                        docs = _docs(files, row, folder)
                        # 3) the form - one last look: did you or Muse apply in the meantime?
                        with engine.connect() as conn:
                            dup = applied_before(conn, user_id, row["title"], row["company"], row["posting_uid"])
                        if dup:
                            _log(engine, user_id, row["posting_uid"], "skipped", dup, url, test=not submit)
                            summary["skipped"].append((name, dup))
                            continue
                        apply_fn = linkedin_apply if row.get("linkedin") else apply_on_page
                        result = apply_fn(page, {**row, "url": url}, profile, docs, submit=submit, login=login)
                        shot_key = ""
                        if not submit and result["outcome"] == "ready":
                            result["outcome"], result["detail"] = "test", "test run: form filled, would be sent now"
                        if result["outcome"] in ("applied", "unconfirmed", "test"):
                            try:
                                shot_key = f"users/{user_id}/autoapply/{row['posting_uid']}-{int(now())}.png"
                                files.put(shot_key, result["page"].screenshot(full_page=False))
                            except Exception:
                                shot_key = ""
                            if result["outcome"] != "test":
                                with engine.begin() as conn:
                                    conn.execute(update(matches).where(and_(matches.c.user_id == user_id,
                                                                            matches.c.posting_uid == row["posting_uid"]))
                                                 .values(status="applied", applied_at=date.today().isoformat()))
                        _log(engine, user_id, row["posting_uid"], result["outcome"], result["detail"],
                             result["page"].url or url, shot_key, test=not submit)
                        summary[result["outcome"] if result["outcome"] in summary else "error"].append(
                            (name, result["detail"]))
                        if result["outcome"] in ("applied", "unconfirmed"):
                            pause()
                            if row.get("linkedin"):              # LinkedIn: a slower pace
                                pause()
                    except Exception as exc:
                        detail = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
                        _log(engine, user_id, row["posting_uid"], "error", detail, url, test=not submit)
                        summary["error"].append((name, detail))
                    finally:
                        if submit:
                            _done_working(engine, user_id, row["posting_uid"])
                        try:
                            for extra in context.pages:
                                extra.close()
                        except Exception:
                            pass
        finally:
            try:                                        # remember the sign-ins for the next run (sealed)
                files.put(state_key, box.seal(json.dumps(context.storage_state())).encode())
                context.close()
            except Exception as exc:
                log.warning("Could not keep the browser session: %s", exc)
            if (tmp / "form-answers.json").exists():          # merge: answers you gave during the run stay
                from . import formanswers
                formanswers.merge_run(files, user_id, (tmp / "form-answers.json").read_bytes())
            if own_pw is not None:
                browser.close()
                own_pw.stop()
    counts = {k: len(v) for k, v in summary.items()}
    summary["logins"] = sorted(asked_logins)
    if mail and user.get("email") and (summary["applied"] or summary["unconfirmed"] or summary["blocked"]):
        try:
            mail(user["email"], f"Pocket applied to {counts['applied']} job(s)",
                 report_text(summary, os.environ.get("MULTI_PUBLIC_URL", "")))
        except Exception as exc:
            log.warning("Apply report not emailed: %s", exc)
    if submit and (summary["applied"] or summary["unconfirmed"] or summary["blocked"]):
        from . import formanswers
        waiting = len(formanswers.pending(files, user_id))
        text = short_report(counts, summary["logins"], os.environ.get("MULTI_PUBLIC_URL", ""))
        if waiting:
            text += (f"\n{waiting} question(s) from application forms wait for your answer: open Pocket and say "
                     "'what do you need', or see Job Hunter → Questions. Answered once, used for every form.")
        notify(engine, box, user_id, text)
    log.info("Pocket apply run for %s: %s", user_id, counts)
    return counts


def whatsapp(engine, box, user_id: str, text: str, http=None) -> bool:
    """A short WhatsApp message through CallMeBot (set up on Profile). False when not set up or it failed."""
    with engine.connect() as conn:
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "callmebot"))).scalar()
    if not sealed:
        return False
    try:
        cfg = json.loads(box.open(sealed))
        if http is None:
            import requests as http
        r = http.get("https://api.callmebot.com/whatsapp.php",
                     params={"phone": cfg["phone"], "text": text[:900], "apikey": cfg["apikey"]}, timeout=30)
        return getattr(r, "status_code", 0) == 200
    except Exception as exc:
        log.warning("WhatsApp report not sent: %s", exc)
        return False


TELEGRAM = "https://api.telegram.org/bot{token}/{method}"


def _telegram_cfg(engine, box, user_id: str) -> dict | None:
    with engine.connect() as conn:
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "telegram"))).scalar()
    try:
        return json.loads(box.open(sealed)) if sealed else None
    except Exception:
        return None


def telegram_find_chat(token: str, http=None) -> str:
    """The chat id of whoever last wrote to this bot ('' if nobody yet). The person sends their bot "hi" first."""
    if http is None:
        import requests as http
    r = http.get(TELEGRAM.format(token=token, method="getUpdates"), params={"timeout": 0}, timeout=20)
    data = r.json() if hasattr(r, "json") else {}
    for upd in reversed(data.get("result") or []):
        chat = ((upd.get("message") or upd.get("edited_message") or {}).get("chat") or {})
        if chat.get("type") == "private" and chat.get("id"):
            return str(chat["id"])
    return ""


def telegram(engine, box, user_id: str, text: str, http=None) -> bool:
    """A message from the person's own Telegram bot to their own chat (set up on Profile)."""
    cfg = _telegram_cfg(engine, box, user_id)
    if not cfg or not cfg.get("chat"):
        return False
    try:
        if http is None:
            import requests as http
        r = http.post(TELEGRAM.format(token=cfg["token"], method="sendMessage"),
                      data={"chat_id": cfg["chat"], "text": text[:4000], "disable_web_page_preview": "true"}, timeout=30)
        return getattr(r, "status_code", 0) == 200
    except Exception as exc:
        log.warning("Telegram report not sent: %s", exc)
        return False


def notify(engine, box, user_id: str, text: str) -> list[str]:
    """The Pocket app (push), Telegram and/or WhatsApp, whichever is set up. Returns where it went."""
    sent = []
    try:
        from . import push
        base = os.environ.get("MULTI_PUBLIC_URL", "").rstrip("/")
        if push.send(engine, box, user_id, "Pocket", text, f"{base}/applications" if base else "/"):
            sent.append("app")
    except Exception as exc:
        log.warning("App notification not sent: %s", exc)
    if telegram(engine, box, user_id, text):
        sent.append("telegram")
    if whatsapp(engine, box, user_id, text):
        sent.append("whatsapp")
    return sent


def short_report(counts: dict, logins: list[str], base_url: str = "") -> str:
    text = (f"Pocket: applied {counts.get('applied', 0)}"
            + (f", sent without confirmation {counts['unconfirmed']}" if counts.get("unconfirmed") else "")
            + f", needs you {counts.get('blocked', 0)}, skipped {counts.get('skipped', 0)}.")
    if logins:
        text += " Login needed for: " + ", ".join(logins) + "."
    if base_url:
        text += f" {base_url.rstrip('/')}/applications"
    return text


def report_text(summary: dict, base_url: str = "") -> str:
    lines = ["Hello,", "", "this is Pocket's report from the last application run.", ""]
    if summary.get("logins"):
        lines += ["Pocket needs a login for: " + ", ".join(summary["logins"]),
                  f"Add it once on the Logins page{(': ' + base_url.rstrip('/') + '/logins') if base_url else ''} "
                  "and Pocket signs in by itself from then on.", ""]
    titles = {"applied": "Applied (confirmed by the site)", "unconfirmed": "Sent, but the site showed no confirmation",
              "blocked": "Blocked: needs you", "error": "Did not work (tried again next run)",
              "skipped": "Skipped by the fit check"}
    for key in ("applied", "unconfirmed", "blocked", "error", "skipped"):
        items = summary.get(key) or []
        if not items:
            continue
        lines.append(f"{titles[key]} ({len(items)}):")
        for name, detail in items[:40]:
            lines.append(f"  - {name}" + (f": {detail}" if key != "applied" else ""))
        lines.append("")
    lines += ["All attempts, with a screenshot of each confirmation: Job Hunter -> Applications by Pocket.", "", "Pocket"]
    return "\n".join(lines)


def still_on(engine, user_id: str) -> bool:
    """Is automatic applying still switched on? Checked before every job, so "stop" works within one job."""
    try:
        with engine.connect() as conn:
            return bool(conn.execute(select(users.c.autoapply).where(users.c.id == user_id)).scalar())
    except Exception:
        return True


def schedule_autoapply(engine) -> int:
    """Queue a run for everyone who switched it on (called at the run times). Returns how many were queued."""
    from . import queue
    from datetime import datetime
    from zoneinfo import ZoneInfo
    slot = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d-%H")
    n = 0
    with engine.begin() as conn:
        for (uid,) in conn.execute(select(users.c.id).where(users.c.autoapply.is_(True), users.c.role == "admin")):
            if queue.enqueue(conn, "autoapply", {}, uid, priority=4, dedupe_key=f"autoapply:{uid}:{slot}",
                             max_attempts=1):
                n += 1
    return n


RUN_HOURS = tuple(int(h) for h in os.environ.get("MULTI_APPLY_HOURS", "8,13,18").split(","))   # Europe/Berlin


def apply_due(clock=None) -> bool:
    """True during a run hour (Berlin time). The whole hour, not just its start: the worker that checks may be busy
    with a 25-minute job search at 8:00. schedule_autoapply queues each run only once per hour."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    t = clock or datetime.now(ZoneInfo("Europe/Berlin"))
    return t.hour in RUN_HOURS


def recent(engine, as_user, user_id: str, limit: int = 200) -> list:
    with as_user(engine, user_id) as conn:
        return conn.execute(select(apply_log.c.id, apply_log.c.at, apply_log.c.outcome, apply_log.c.detail, apply_log.c.url,
                                   apply_log.c.shot_key, postings.c.title, postings.c.company)
                            .join(postings, postings.c.uid == apply_log.c.posting_uid, isouter=True)
                            .where(apply_log.c.user_id == user_id)
                            .order_by(apply_log.c.at.desc()).limit(limit)).all()


def counts_today(engine, user_id: str) -> dict:
    start = time.mktime(date.today().timetuple())
    with engine.connect() as conn:
        rows = conn.execute(select(apply_log.c.outcome, func.count()).where(and_(
            apply_log.c.user_id == user_id, apply_log.c.at >= start, apply_log.c.outcome != WORKING)).group_by(apply_log.c.outcome)).all()
    return {o: n for o, n in rows}



