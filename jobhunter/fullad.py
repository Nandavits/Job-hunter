"""The full ad text for a job whose own page cannot be read.

Some sites forbid automatic reading (englishjobs.de links, many job-board links in alert emails). Job Hunter does
not go around that. It looks for the SAME job where reading is allowed:
  1. a copy it already has from another source (the company's careers page, another job board);
  2. the Bundesagentur fuer Arbeit job search (public API) - many StepStone / Indeed ads are listed there too.
If neither has it, you can paste the ad text on the job's page in the dashboard.
"""
from __future__ import annotations

import logging

from .dedupe import same_job

log = logging.getLogger(__name__)

MIN_TEXT = 300            # shorter than this is a summary, not an ad


def from_copies(store, job: dict) -> str:
    """The longest ad text among stored copies of the same role (any status: a hidden copy still has its ad)."""
    from sqlalchemy import select

    from .storage import jobs_table
    with store.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(jobs_table.c.uid, jobs_table.c.company, jobs_table.c.title,
                                                     jobs_table.c.description)).mappings()]
    texts = [r["description"] or "" for r in rows
             if r["uid"] != job.get("uid") and len(r["description"] or "") >= MIN_TEXT
             and same_job(job.get("company") or "", job.get("title") or "", r["company"] or "", r["title"] or "")]
    return max(texts, key=len) if texts else ""


def from_job_agency(session, job: dict) -> str:
    """Search the Bundesagentur job search for this title and company; read the matching ad."""
    from .collectors import arbeitsagentur as ba
    title, company = (job.get("title") or "").strip(), (job.get("company") or "").strip()
    if not title or not company:
        return ""
    from . import career
    for found in (career.agency_search(session, title),):
        for hit in found or []:
            if same_job(career.clean_company(company), title, hit.company, hit.title):
                try:
                    text = ba.parse_detail(ba.fetch_detail(session, hit.external_id))
                except Exception as exc:
                    log.debug("Job agency detail failed: %s", exc)
                    text = ""
                if len(text) >= MIN_TEXT:
                    log.info("Full ad for %s - %s found at the job agency", company, title)
                    return text
    return ""


def find_full_ad(store, session, job: dict) -> str:
    """The ad text from a source that allows reading, or '' if none has this job."""
    return from_copies(store, job) or from_job_agency(session, job)
