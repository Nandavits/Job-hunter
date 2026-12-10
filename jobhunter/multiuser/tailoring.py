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
from sqlalchemy import and_, select, update

from .collect import use_budget, user_settings
from .schema import matches, postings, profiles, secrets_table

log = logging.getLogger("jobhunter")
MODEL = os.environ.get("MULTI_MODEL", "claude-sonnet-5-5")


class OverBudget(Exception):
    """Today's limit is reached; the task is retried tomorrow-ish (not counted as a failure)."""


AUTO_PER_DAY = int(os.environ.get("MULTI_AUTO_CVS", "3"))   # CVs made without asking, per day (own allowance)


def run_tailor(engine, files, box, user_id: str, posting_uid: str, *, tailor_fn=None, documents_fn=None,
               auto: bool = False) -> dict:
    from ..documents import make_documents
    from ..humanize import humanize_paragraphs
    from ..pipeline import profile_for_job
    from ..tailor import doc_language, tailor
    tailor_fn = tailor_fn or tailor
    documents_fn = documents_fn or make_documents
    with engine.connect() as conn:
        job = conn.execute(select(postings).where(postings.c.uid == posting_uid)).mappings().first()
        mine = conn.execute(select(matches.c.status).where(and_(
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
    if auto:                                           # made by itself: a small allowance of its own, so
        if not use_budget(engine, user_id, kind="tailor-auto", limit=AUTO_PER_DAY):   # your clicks always work
            return {"skipped": "today's automatic CVs are done"}
    elif not use_budget(engine, user_id):
        raise OverBudget("daily CV limit reached")
    api_key = box.open(sealed)
    settings = user_settings(prof["profile_yaml"], prof["config_yaml"])
    job = dict(job)
    profile = profile_for_job(settings.profile, job)
    language = doc_language(job, settings.config)
    t = tailor_fn(profile, job, api_key=api_key, model=MODEL, language=language)
    if settings.config.get("tailoring", {}).get("humanize", True):
        try:
            t.letter_paragraphs = humanize_paragraphs(t.letter_paragraphs, profile, api_key=api_key, model=MODEL)
        except Exception as exc:                       # the letter is still usable without this step
            log.warning("Humanizing the letter failed: %s", exc)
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
    with engine.begin() as conn:
        conn.execute(update(matches).where(and_(matches.c.user_id == user_id, matches.c.posting_uid == posting_uid))
                     .values(status="prepared", cv_key=keys.get("cv", ""), letter_key=keys.get("letter", "")))
    log.info("Prepared %s – %s for %s (%s)", job["company"], job["title"], user_id, getattr(t, "engine", "?"))
    return {"prepared": posting_uid, "files": list(keys.values())}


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
