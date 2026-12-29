"""CV + cover letter for one user and one job, with the user's OWN AI key, inside their daily budget.

The documents are made in a temporary folder and then moved into file storage under users/<id>/docs/<job>/,
so no worker keeps anybody's files on its own disk.
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

import yaml
from sqlalchemy import and_, func, or_, select, update

from .collect import use_budget, user_settings
from .queue import enqueue
from .schema import ai_checks, matches, now, postings, profiles, secrets_table, tasks, usage, users

log = logging.getLogger("jobhunter")
MODEL = os.environ.get("MULTI_MODEL", "claude-sonnet-5-5")


class OverBudget(Exception):
    """Today's limit is reached; the task is retried tomorrow-ish (not counted as a failure)."""


AUTO_DEFAULT = int(os.environ.get("MULTI_AUTO_CVS", "3"))   # CVs made without asking, per day, unless set on Profile
FULL_AD = 200                                              # longer than this: a real ad to tailor to


def run_tailor(engine, files, box, user_id: str, posting_uid: str, *, tailor_fn=None, documents_fn=None,
               auto: bool = False) -> dict:
    from ..documents import make_documents
    from ..tailor import tailor
    tailor_fn = tailor_fn or tailor
    documents_fn = documents_fn or make_documents
    with engine.connect() as conn:
        job = conn.execute(select(postings).where(postings.c.uid == posting_uid)).mappings().first()
        mine = conn.execute(select(matches.c.status, matches.c.cv_key).where(and_(
            matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))).first()
        prof = conn.execute(select(profiles).where(profiles.c.user_id == user_id)).mappings().first()
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).scalar()
    if not job or not mine or not prof:
        return {"skipped": "job, match or profile missing"}
    if mine[0] not in ("new", "prepared"):
        return {"skipped": f"status {mine[0]}"}
    if not sealed:
        return {"skipped": "no AI key"}
    if auto:
        from ..models import is_snippet
        from .fitcheck import reads_ads
        if is_snippet(job["description"]) and reads_ads(engine, user_id):    # made from the whole ad, not from a piece
            return {"skipped": "waits until the whole ad was read"}
    if auto and mine[1]:
        return {"skipped": "already has a CV"}
    if auto:                                           # made by itself: an allowance of its own, so
        if not use_budget(engine, user_id, kind="tailor-auto", limit=auto_allowance(engine, user_id)):  # clicks always work
            return {"skipped": "today's automatic CVs are done"}
    elif not use_budget(engine, user_id):
        raise OverBudget("daily CV limit reached")
    try:
        return _make(engine, files, box, user_id, posting_uid, job, prof, sealed, tailor_fn, documents_fn)
    except Exception:
        give_back(engine, user_id, "tailor-auto" if auto else "tailor")   # a failed CV does not use the allowance
        raise


def give_back(engine, user_id: str, kind: str) -> None:
    import datetime as _dt
    today = _dt.date.today().isoformat()
    with engine.begin() as conn:
        conn.execute(update(usage).where(and_(usage.c.user_id == user_id, usage.c.day == today, usage.c.kind == kind,
                                              usage.c.count > 0)).values(count=usage.c.count - 1))


def clean_job(job: dict) -> dict:
    """The job as it goes into a CV and letter: the real title, company and town. Jobs stored from alert emails before
    24 Dec 2026 have them mixed up ('Hays is hiring for a Data Scientist role. This is based on your alert ...',
    company 'Fielmann AG - Hamburg', a piece of the ad as the town): 15 of 74 sent letters greeted the job title.
    A company that is not known for sure becomes '' (the letter then says 'Dear Hiring Team')."""
    from ..collectors.email_alerts import _is_sentence, tidy_company
    from ..inbox import _is_role
    from .autoapply import clean_title_company
    title, company = clean_title_company(job.get("title") or "", job.get("company") or "")
    company, location = tidy_company(company), job.get("location") or ""
    raw = tidy_company(job.get("company") or "")
    if "indeed." in (job.get("url") or "") and " - " in raw:              # Indeed: 'Fielmann AG - Hamburg'
        company, town = (x.strip() for x in raw.rsplit(" - ", 1))
        location = town if not location or _is_sentence(location) else location
    if _is_sentence(location):
        location = ""
    if _is_role(company) or company.lower() == title.lower() or company.endswith(("...", "…")):
        company = ""
    return {**job, "title": title, "company": company, "location": location}


def _make(engine, files, box, user_id, posting_uid, job, prof, sealed, tailor_fn, documents_fn) -> dict:
    from ..humanize import humanize_paragraphs
    from ..pipeline import profile_for_job
    from ..tailor import doc_language
    api_key = box.open(sealed)
    settings = user_settings(prof["profile_yaml"], prof["config_yaml"])
    job = clean_job(dict(job))
    profile = profile_for_job(settings.profile, job)
    language = doc_language(job, settings.config)
    t = tailor_fn(profile, job, api_key=api_key, model=MODEL, language=language)
    if settings.config.get("tailoring", {}).get("humanize", True):
        try:
            before = list(t.letter_paragraphs)
            t.letter_paragraphs = humanize_paragraphs(t.letter_paragraphs, profile, api_key=api_key, model=MODEL)
            from ..letter import weak_sentences
            from ..similar import check_claims
            if check_claims({"letter": "\n".join(t.letter_paragraphs)}, profile) or \
                    len(weak_sentences(t.letter_paragraphs, True)) > len(weak_sentences(before, True)):
                t.letter_paragraphs = before               # the rewrite added a tool or a gap: undo
        except Exception as exc:                       # the letter is still usable without this step
            log.warning("Humanizing the letter failed: %s", exc)
    from ..letter import calm_frequency
    calm_frequency(t, profile)
    keys = {}
    with tempfile.TemporaryDirectory() as tmp:
        photo = f"users/{user_id}/photo/cv.jpg"         # uploaded on the Profile page
        personal = dict(profile.get("personal") or {})
        if files.exists(photo):
            (Path(tmp) / "photo").mkdir()
            (Path(tmp) / "photo" / "photo.jpg").write_bytes(files.get(photo))
            personal["photo"] = str(Path(tmp) / "photo" / "photo.jpg")
        else:
            personal.pop("photo", None)                 # a laptop file name means nothing on the server
        profile = {**profile, "personal": personal}
        docs = documents_fn(profile, t, job, Path(tmp), make_pdf=settings.config.get("tailoring", {}).get("make_pdf", True))
        for kind in ("cv", "letter"):
            path = docs.get(f"{kind}_pdf") or docs.get(f"{kind}_docx")
            if path and Path(path).exists():
                key = f"users/{user_id}/docs/{posting_uid}/{Path(path).name}"
                files.put(key, Path(path).read_bytes())
                keys[kind] = key
    report = " · ".join(x for x in (getattr(t, "keyword_report", ""), getattr(t, "note", "")) if x)
    with engine.begin() as conn:
        old = conn.execute(select(matches.c.notes).where(and_(matches.c.user_id == user_id,
                                                              matches.c.posting_uid == posting_uid))).scalar() or ""
        kept = "\n".join(l for l in old.splitlines() if not l.startswith(("Ad keywords:", "Standard CV used:")))
        notes = "\n".join(x for x in (report, kept) if x)[:4000]       # the keyword report on top, your notes stay
        conn.execute(update(matches).where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))
                     .values(status="prepared", cv_key=keys.get("cv", ""), letter_key=keys.get("letter", ""),
                             notes=notes))
    log.info("Prepared %s – %s for %s (%s)", job["company"], job["title"], user_id, getattr(t, "engine", "?"))
    return {"prepared": posting_uid, "files": list(keys.values())}



def general_cv(files, user_id: str, profile_yaml: str, config_yaml: str, fmt: str = "pdf",
               documents_fn=None) -> tuple[bytes, str]:
    """The person's CV as it stands in their profile, for no particular job: no AI call, nothing counted.
    Their own bullet order is kept (they put the strongest first). Returns (file content, file name);
    a PDF when asked for and this machine can make one, otherwise the Word file."""
    from ..documents import make_documents
    from ..tailor import fallback
    documents_fn = documents_fn or make_documents
    settings = user_settings(profile_yaml, config_yaml)
    profile = settings.profile
    title = str(profile.get("default_title") or "")
    job = {"title": title, "company": "", "location": "", "url": "", "language": "en", "description": ""}
    t = fallback(profile, job)
    if title:
        t.title = title
    t.bullet_order = {i: list(range(len(exp.get("bullets") or [])))
                      for i, exp in enumerate(profile.get("experience") or [])}
    with tempfile.TemporaryDirectory() as tmp:
        photo = f"users/{user_id}/photo/cv.jpg"
        personal = dict(profile.get("personal") or {})
        if files.exists(photo):
            (Path(tmp) / "photo").mkdir()
            (Path(tmp) / "photo" / "photo.jpg").write_bytes(files.get(photo))
            personal["photo"] = str(Path(tmp) / "photo" / "photo.jpg")
        else:
            personal.pop("photo", None)
        docs = documents_fn({**profile, "personal": personal}, t, job, Path(tmp), make_pdf=(fmt == "pdf"))
        path = docs.get("cv_pdf") if fmt == "pdf" else None
        if not path or not Path(path).exists():
            path = docs["cv_docx"]
        who = "_".join(str(personal.get(k) or "").split()[0] for k in ("first_name", "last_name") if personal.get(k))
        return Path(path).read_bytes(), f"CV_{who or 'me'}{Path(path).suffix}"


def auto_allowance(engine, user_id: str) -> int:
    with engine.connect() as conn:
        n = conn.execute(select(users.c.auto_cvs).where(users.c.id == user_id)).scalar()
    return AUTO_DEFAULT if n is None else int(n)


def queue_auto_cvs(engine, user_id: str) -> int:
    """Every open job gets its own CV + letter by itself: newest first, one task after the other, up to the
    person's daily number. A job with a full ad waits for the fit check; a snippet-only job goes right away.
    Returns how many were queued."""
    from ..models import is_snippet
    from .fitcheck import NEEDS_READING, reads_ads
    today = __import__("datetime").date.today().isoformat()
    reader = reads_ads(engine, user_id)
    with engine.begin() as conn:
        if not conn.execute(select(secrets_table.c.name).where(and_(
                secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).first():
            return 0
        allowance = conn.execute(select(users.c.auto_cvs).where(users.c.id == user_id)).scalar()
        allowance = AUTO_DEFAULT if allowance is None else int(allowance)
        used = conn.execute(select(usage.c.count).where(and_(usage.c.user_id == user_id, usage.c.day == today,
                                                             usage.c.kind == "tailor-auto"))).scalar() or 0
        waiting = {__import__("json").loads(r[0]).get("posting") for r in conn.execute(
            select(tasks.c.payload).where(and_(tasks.c.user_id == user_id, tasks.c.kind == "tailor",
                                               tasks.c.status.in_(("queued", "running")))))}
        room = allowance - used - len(waiting)
        if room <= 0:
            return 0
        m, p = matches.c, postings.c
        checked = select(ai_checks.c.posting_uid).where(and_(ai_checks.c.user_id == user_id,
                                                             ai_checks.c.posting_uid == m.posting_uid)).exists()
        ad_len = func.length(func.coalesce(p.description, ""))
        rows = conn.execute(
            select(m.posting_uid, p.description)
            .join(postings, p.uid == m.posting_uid)
            .where(and_(m.user_id == user_id, m.status == "new", func.coalesce(m.cv_key, "") == "",
                        p.closed.is_(False),
                        # the user's assistant still has to read the ad: a CV is made from the whole ad, not a piece
                        func.coalesce(m.excluded_reason, "").notlike(NEEDS_READING + "%") if reader else True,
                        # a full ad: after the fit check read it (it may skip the job); only a snippet: right away,
                        # tailored to the title, company and the snippet (better than the general CV)
                        or_(and_(ad_len > FULL_AD, checked), ad_len <= FULL_AD)))
            .order_by(p.collected_at.desc(), m.score.desc()).limit(500)).all()
        queued = 0
        for uid, text in rows:                          # ids go up in this order, so the queue keeps it
            if uid in waiting or queued >= room or (reader and is_snippet(text)):
                continue
            if enqueue(conn, "tailor", {"posting": uid, "auto": True}, user_id, priority=6,
                       dedupe_key=f"tailor:{user_id}:{uid}:auto:{today}"):
                queued += 1
    if queued:
        log.info("Queued %s automatic CVs for %s", queued, user_id)
    return queued


def profile_ok(text: str) -> str:
    """'' when the profile can be used, else what is wrong (shown on the account page)."""
    try:
        data = yaml.safe_load(text or "") or {}
    except yaml.YAMLError as exc:
        return f"The profile is not valid YAML: {exc}"
    if not isinstance(data, dict):
        return "The profile must be a YAML mapping (name: value lines)."
    me = data.get("personal") or {}
    if not (me.get("first_name") and me.get("last_name")):
        return "The profile needs personal: first_name and last_name."
    return ""
