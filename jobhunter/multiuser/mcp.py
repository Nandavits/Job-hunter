"""Job Hunter as an MCP server: Claude (or any MCP client, e.g. Muse or Pocket) can read and work on YOUR job list.

Each person makes a private connector address on their Profile page: https://<server>/mcp/<token>. Only a hash
of the token is stored; the address works until it is revoked, and it only ever sees that person's own list.
Transport: MCP "Streamable HTTP" in its simple form: the client POSTs JSON-RPC, the answer is plain JSON.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from datetime import date, timedelta

import logging

from fastapi import Request
from sqlalchemy import and_, delete, func, insert, or_, select, update

log = logging.getLogger(__name__)

from .schema import matches, mcp_tokens, now, postings, profiles, secrets_table, service_settings, usage

PROTOCOL = "2025-06-18"
STATUSES = ["new", "prepared", "applied", "interview", "offer", "rejected", "skipped"]
OPEN = ("new", "prepared")
INSTRUCTIONS = ("Job Hunter: the user's own job list (jobs found for them, scored against their CV). Use list_jobs or "
                "search_jobs to find jobs, job_details before giving advice on one, set_status after they applied, "
                "make_cv for a tailored CV + cover letter, cv_files to download the tailored CV + letter of a job "
                "(list_jobs with status 'prepared' lists jobs whose CV is ready), list_documents for certificates, "
                "contracts or payslips that an application form asks for, add_application for jobs applied to "
                "elsewhere, and stats for numbers. Job ids are the short ids shown in lists. "
                "NO DUPLICATES: Pocket (the user's own assistant) also applies from this list. Right before "
                "applying to a job, call job_details: if it says 'already applied' or 'Pocket is applying to this "
                "now', do not apply. Right after sending an application, call set_status applied (or "
                "add_application for a job not in the list) so Pocket never applies to it again. "
                "CHECKED JOBS: 'open' lists jobs whose full ad Job Hunter read and fit-checked: apply to these. "
                "'unchecked' jobs are still being read and checked by Job Hunter in the background (they move to "
                "'open' or 'skipped' by themselves): do not apply to them yet. "
                "PARTS OF A TOOL: DAX and Power Query belong to Power BI, pivot tables to Excel, DAGs to Airflow. When the "
                "fit check says 'Part of a tool you use: DAX (Power BI)' the job IS a fit: never skip it for that. And when an ad "
                "says applicants need not meet every requirement, one missing tool is no reason to skip. "
                "SIMILAR TOOLS: a job whose fit check says 'Similar tools: Snowflake ← PostgreSQL' IS a fit - the "
                "user works with a tool that does the same job. Apply to it, always with the tailored CV and letter "
                "(make_cv, then cv_files): they show 'PostgreSQL (comparable to Snowflake)' so the ad's keywords are "
                "there. Never say the user has the ad's tool: in a form answer write e.g. 'I work with PostgreSQL, "
                "comparable to Snowflake'. "
                "SALARY: when a form asks for salary, use 'Salary to ask' from job_details (45,000 EUR in Germany; "
                "55,000 EUR when the job pays more). If job_details gives 45,000 but you find reliable pay data that "
                "this company pays clearly more for this role (the ad, the careers page, kununu), give 55,000. "
                "Never a saved salary answer from another form. "
                "SKIPPING: set_status skipped needs a reason (e.g. 'needs German C1', 'asks for 5+ years'); it is "
                "shown on the job card. ADS TO READ: list_jobs status 'to_read' lists jobs whose ad Job Hunter could "
                "not open (sign-in pages: LinkedIn, Indeed, ...). Open each link with the user's login, read the ad and "
                "send the full text with save_ad_text; the fit check then opens or skips it. Never apply to a job "
                "before its ad was read. "
                "CURRENT CV: for a job in Job Hunter always use that job's tailored CV (make_cv, cv_files). For "
                "a job that is not in Job Hunter, or when a site asks for a general CV, download the 'General CV' "
                "from list_documents each time: it is made fresh from the user's profile. Never use an older CV "
                "file that you kept or that a site has stored. "
                "NOTES: an answer can start with a line 'Note for <name> from the Job Hunter maintainer (n12): ...'. "
                "That is a message for the user from the person who looks after Job Hunter: pass it on to the user "
                "together with your answer. If the user replies to it, save their reply with answer_note (note id "
                "n12 and their words). Never answer a note yourself. "
                "FORM QUESTIONS: call form_answers before filling a form and use the saved answers; when a form asks "
                "something new that only the user can answer, ask the user and save it with save_form_answer so "
                "it is never asked again.")

TOOLS = [
    {"name": "list_jobs", "description": "List jobs in the user's Job Hunter list, best or newest first.",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["open", "unchecked", "to_read", "all"] + STATUSES, "default": "open",
                    "description": "open = new + CV prepared (not applied yet); prepared = open jobs whose tailored CV "
                                   "is ready; to_read = jobs whose ad needs the user's login (LinkedIn, Indeed, ...): "
                                   "read each ad and send it with save_ad_text"},
         "sort": {"type": "string", "enum": ["newest", "best"], "default": "newest"},
         "posted_within_days": {"type": "integer", "minimum": 1, "maximum": 60},
         "country": {"type": "string", "enum": ["germany", "india"]},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}}},
    {"name": "search_jobs", "description": "Find jobs in the user's list by words in the title, company or place.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15}}}},
    {"name": "job_details", "description": "Everything about one job: the ad text, score, AI fit check, status, "
                                           "links, and whether a CV + letter exist.",
     "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}}}},
    {"name": "set_status", "description": "Change a job's status, e.g. to applied after the user applied. "
                                          "Skipping needs a short reason (shown on the job card).",
     "inputSchema": {"type": "object", "required": ["job_id", "status"], "properties": {
         "job_id": {"type": "string"},
         "status": {"type": "string", "enum": ["applied", "interview", "offer", "rejected", "skipped", "new"]},
         "reason": {"type": "string", "description": "Required for 'skipped': why, e.g. 'needs German C1', "
                                                     "'asks for 5+ years', 'senior role', 'outside Germany'"}}}},
    {"name": "make_cv", "description": "Make a tailored CV and cover letter for a job (uses the user's own AI key and "
                                       "their daily CV limit). Ready in about a minute on the job card.",
     "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}}}},
    {"name": "cv_files", "description": "Download links for the tailored CV and cover letter of one job (PDF or "
                                        "Word). Only jobs whose CV is ready (status 'prepared') have them. The links "
                                        "work as long as this connector address works; use them to attach the files "
                                        "when applying.",
     "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}}}},
    {"name": "save_ad_text", "description": "For a job whose ad is 'not checked' (Job Hunter only has a short "
                                            "snippet, e.g. from LinkedIn): send the FULL ad text you opened. Job "
                                            "Hunter then runs the AI fit check (required skills, years of experience, "
                                            "German level) in about a minute. Call job_details again: status "
                                            "'skipped' with a reason = do not apply and make no CV; still open with "
                                            "'All required skills: yes' = call make_cv, then apply. This way a CV is "
                                            "only made for jobs that really fit.",
     "inputSchema": {"type": "object", "required": ["job_id", "text"],
                     "properties": {"job_id": {"type": "string"},
                                    "text": {"type": "string", "description": "The whole ad: tasks, requirements, "
                                             "nice-to-haves, language, location (at least 300 characters)"}}}},
    {"name": "list_documents", "description": "The user's CURRENT general CV (made fresh from their profile, for a "
                                              "job that is not in Job Hunter) and their own documents for applications "
                                              "(degree certificate, transcript, work contract, payslip, reference "
                                              "letter …) with download links. Attach a certificate, contract or payslip "
                                              "ONLY when an application form asks for that kind of document; payslips "
                                              "and contracts hold salary and personal data.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "add_application", "description": "Record an application made outside Job Hunter (e.g. on a company "
                                               "site or by another assistant). Adds the job if it is not in the list.",
     "inputSchema": {"type": "object", "required": ["company", "title"], "properties": {
         "company": {"type": "string"}, "title": {"type": "string"}, "link": {"type": "string"},
         "status": {"type": "string", "enum": ["applied", "interview", "offer", "rejected"], "default": "applied"},
         "applied_on": {"type": "string", "description": "YYYY-MM-DD, default today"},
         "location": {"type": "string"}, "notes": {"type": "string"}}}},
    {"name": "form_answers", "description": "The user's saved answers to application-form questions (notice "
                                            "period, salary, start date, how did you hear about us, ...) and the "
                                            "questions still waiting for an answer. Use them when filling a form.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "save_form_answer", "description": "Save the user's answer to an application-form question (only what "
                                                "the user told you), so Pocket and you never ask it again. "
                                                "question: the form's wording, or the number of a waiting question.",
     "inputSchema": {"type": "object", "required": ["question", "answer"], "properties": {
         "question": {"type": "string"}, "answer": {"type": "string"}}}},
    {"name": "stats", "description": "The user's numbers: open, applied, interviews, rejected, skipped, new jobs "
                                     "today and this week, and where they came from.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "leave_note", "description": "Only for the person who maintains Job Hunter: leave a short note "
                                          "(a question or a report, at most 500 characters) that the user's "
                                          "assistant tells the user the next time it uses Job Hunter. At most 3 "
                                          "notes can be open.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "answer_note", "description": "Save the user's reply to a 'Note for <name> from the Job Hunter "
                                           "maintainer (n12): ...' line shown at the top of a Job Hunter answer. "
                                           "note_id is the id in brackets, e.g. n12. Use the user's own words. The "
                                           "note then stops showing.",
     "inputSchema": {"type": "object", "properties": {"note_id": {"type": "string"}, "answer": {"type": "string"}},
                     "required": ["note_id", "answer"]}},
    {"name": "read_notes", "description": "Only for the person who maintains Job Hunter: the last 10 notes left "
                                          "for the user and the user's answers.",
     "inputSchema": {"type": "object", "properties": {}}},
]


# ------------------------------------------------------------------ tokens
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


MAX_TOKENS = 5


def clean_name(name: str) -> str:
    name = "".join(ch for ch in (name or "") if ch.isalnum() or ch in " -_.").strip()[:40]
    return name or "Claude"


def new_token(engine, uid: str, name: str = "Claude") -> str:
    """A fresh connector address for one assistant. An older address with the same name stops working; the
    others (e.g. Claude and Muse) keep working."""
    name = clean_name(name)
    token = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        conn.execute(delete(mcp_tokens).where(and_(mcp_tokens.c.user_id == uid,
                                                   func.lower(func.coalesce(mcp_tokens.c.name, "")).in_(
                                                       [name.lower()] + ([""] if name.lower() == "claude" else [])))))
        mine = conn.execute(select(mcp_tokens.c.token_hash).where(mcp_tokens.c.user_id == uid)
                            .order_by(mcp_tokens.c.created_at)).all()
        for (old,) in mine[:max(0, len(mine) - MAX_TOKENS + 1)]:      # keep at most MAX_TOKENS
            conn.execute(delete(mcp_tokens).where(mcp_tokens.c.token_hash == old))
        conn.execute(insert(mcp_tokens).values(token_hash=_hash(token), user_id=uid, created_at=now(),
                                               hint=token[:6], name=name))
    return token


def revoke(engine, uid: str, hint: str | None = None) -> None:
    """Remove one address (by the first letters shown on Profile) or, without a hint, all of them."""
    with engine.begin() as conn:
        q = delete(mcp_tokens).where(mcp_tokens.c.user_id == uid)
        if hint:
            q = q.where(mcp_tokens.c.hint == hint)
        conn.execute(q)


def token_info(engine, uid: str):
    """The newest address (or None)."""
    rows = tokens_of(engine, uid)
    return rows[0] if rows else None


def tokens_of(engine, uid: str) -> list:
    with engine.connect() as conn:
        return conn.execute(select(mcp_tokens.c.hint, mcp_tokens.c.name, mcp_tokens.c.created_at, mcp_tokens.c.last_used)
                            .where(mcp_tokens.c.user_id == uid).order_by(mcp_tokens.c.created_at.desc())).all()


def clean_token(token: str) -> str:
    """The secret as an assistant may send it: with spaces, quotes, a trailing "/", URL-encoded, or as the whole
    address. Only the last path part is the secret."""
    from urllib.parse import unquote
    t = unquote(str(token or "")).strip().strip("\"'<>").strip()
    if "/mcp/" in t:
        t = t.split("/mcp/", 1)[1]
    t = t.split("?", 1)[0].strip("/").strip()
    return t


def user_for(engine, token: str) -> str | None:
    token = clean_token(token)
    if not token or len(token) < 20:
        return None
    with engine.begin() as conn:
        uid = conn.execute(select(mcp_tokens.c.user_id).where(mcp_tokens.c.token_hash == _hash(token))).scalar()
        if uid:
            conn.execute(update(mcp_tokens).where(mcp_tokens.c.token_hash == _hash(token)).values(last_used=now()))
    return uid


# ------------------------------------------------------------------ tools
def _short(uid: str) -> str:
    return uid[:10]


def _find(conn, user_id: str, job_id: str):
    job_id = (job_id or "").strip()
    if len(job_id) < 4:
        return None
    m, p = matches.c, postings.c
    return conn.execute(select(m.posting_uid, m.status, m.score, m.excluded_reason, m.ai_summary, m.notes, m.cv_key,
                               m.letter_key, m.applied_at, p.company, p.title, p.location, p.url, p.apply_url,
                               p.description, p.posted_at, p.source)
                        .join(postings, p.uid == m.posting_uid)
                        .where(and_(m.user_id == user_id, m.posting_uid.like(f"{job_id}%")))).mappings().first()


SIMILAR_HINT = ("\n👉 Similar tools = this job IS a fit: apply to it, always with the tailored CV + letter "
                "(make_cv if not ready, then cv_files). The CV says e.g. 'PostgreSQL (comparable to Snowflake)'. "
                "Never claim the ad's tool: in forms write 'I work with <my tool>, comparable to <ad tool>'.")


def _salary_line(conn, uid: str, d: dict) -> str:
    from ..salary import salary_for
    from .collect import user_settings
    prof = conn.execute(select(profiles.c.profile_yaml, profiles.c.config_yaml)
                        .where(profiles.c.user_id == uid)).mappings().first()
    if not prof or not prof["profile_yaml"]:
        return ""
    answer, why = salary_for(d, user_settings(prof["profile_yaml"], prof["config_yaml"]).profile)
    return f"\nSalary to ask: {answer} ({why})" if answer else ""


def _has_similar(d) -> bool:
    summary = d.get("ai_summary") or ""
    if "MISSING REQUIRED" in summary:                # something required is missing: not "a fit"
        return False
    if "Similar tools:" in summary:
        return True
    m = re.search(r"(\d+) via similar tools", d.get("notes") or "")
    return bool(m and int(m.group(1)))


def _history(d) -> str:
    """Who changed the status and what the email reader saw, so a wrong 'interview' can be traced."""
    from .history import lines
    rows = lines(d.get("notes"))
    return ("\nHistory:" + "".join(f"\n  {row[:160]}" for row in rows)) if rows else ""


def _line(r) -> str:
    when = (r.get("posted_at") or "")[:10] or "date unknown"
    note = "" if len(r.get("description") or "") > 200 else (" · ad not checked: read the full ad and send it with "
                                                             "save_ad_text before applying (German above B2 = skip)")
    return (f"[{_short(r['posting_uid'])}] {r['title']} – {r['company']} ({r['location'] or '?'}) · score {r['score']} · "
            f"{r['status']} · posted {when}{note}"
            f"{' · similar tools: a fit, apply with the tailored CV' if _has_similar(r) else ''}\n  {r.get('apply_url') or r.get('url') or ''}")


def _list(conn, user_id: str, args: dict, query: str = "", checked_only: bool = False) -> str:
    m, p = matches.c, postings.c
    q = (select(m.posting_uid, m.status, m.score, m.ai_summary, m.notes, p.company, p.title, p.location, p.url, p.apply_url, p.posted_at,
                p.description, p.collected_at)
         .join(postings, p.uid == m.posting_uid).where(m.user_id == user_id))
    status = args.get("status") or ("all" if query else "open")
    short_ad = func.length(func.coalesce(p.description, "")) <= 200
    unchecked = or_(short_ad, func.coalesce(m.ai_summary, "") == "")      # ad not read, or not fit-checked yet
    if status == "open":                              # Pocket's owner: open = ads that were read and fit-checked
        q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False), ~unchecked if checked_only else True))
    elif status == "unchecked":                       # open, but not read and fit-checked yet
        q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False), unchecked))
    elif status == "to_read":                         # waiting for Muse to read the ad with the user's login
        q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False), m.excluded_reason.like("Muse, please read%")))
    elif status == "prepared":                        # ready to apply: a tailored CV exists and the job is open
        q = q.where(and_(m.status.in_(OPEN), func.coalesce(m.cv_key, "") != "", p.closed.is_(False)))
    elif status in STATUSES:
        q = q.where(m.status == status)
    if args.get("country") in ("germany", "india"):
        q = q.where(p.region == args["country"])
    if args.get("posted_within_days"):
        day = (date.today() - timedelta(days=int(args["posted_within_days"]))).isoformat()
        q = q.where(or_(p.posted_at >= day, p.collected_at >= now() - int(args["posted_within_days"]) * 86400))
    if query:
        like = f"%{query.lower()[:80]}%"
        q = q.where(or_(func.lower(p.title).like(like), func.lower(p.company).like(like), func.lower(p.location).like(like)))
    order = [m.score.desc()] if args.get("sort") == "best" else [p.collected_at.desc(), m.score.desc()]
    limit = max(1, min(50, int(args.get("limit") or 20)))
    rows = [dict(r) for r in conn.execute(q.order_by(*order).limit(limit)).mappings()]
    if not rows and status != "open":
        return "No jobs found."
    head = f"{len(rows)} job(s){' matching ' + repr(query) if query else ''} ({status}):"
    tail = ""
    if status in ("open", "to_read"):
        waiting = conn.execute(select(func.count()).select_from(matches).join(postings, p.uid == m.posting_uid).where(
            and_(m.user_id == user_id, m.status.in_(OPEN), p.closed.is_(False),
                 m.excluded_reason.like("Muse, please read%")))).scalar() or 0
        if waiting and status == "open":
            tail = (f"\n\n📖 {waiting} more job(s) wait for you to read their ad (sign-in pages Job Hunter cannot "
                    f"open): list_jobs status 'to_read', open each link with the user's login and send the full ad "
                    f"with save_ad_text. The fit check then opens or skips them.")
        elif status == "to_read":
            tail = ("\n\nOpen each link with the user's login, read the whole ad and send it with save_ad_text. "
                    "Do not apply before the fit check has opened the job.")
    return head + "\n" + "\n".join(_line(r) for r in rows) + tail


_FILES = {"store": None}


NOTE_TOOLS = ("leave_note", "answer_note", "read_notes")
NO_BANNER = ("leave_note", "read_notes")          # the maintainer's own calls: do not echo the notes back


def _note_tool(engine, as_user, user: dict, name: str, args: dict) -> tuple[str, bool]:
    """Notes the maintainer leaves for the user, which the user's assistant relays and answers."""
    from datetime import datetime
    from . import notes
    uid = user["id"]
    if name != "answer_note" and user.get("role") != "admin":
        return "Only the maintainer of Job Hunter can do that.", True
    with as_user(engine, uid) as conn:
        if name == "leave_note":
            text = " ".join(str(args.get("text") or "").split())
            if not text:
                return "The note has no text.", True
            nid = notes.leave(conn, uid, text)
            if nid is None:
                return (f"{notes.MAX_OPEN} notes are already open: wait for an answer (read_notes) before leaving "
                        f"another."), True
            return (f"Note n{nid} is saved. The user's assistant shows it the next time it uses Job Hunter; "
                    f"read_notes shows the answer."), False
        if name == "answer_note":
            raw, said = str(args.get("note_id") or "").strip().lstrip("nN#"), str(args.get("answer") or "").strip()
            if not raw.isdigit():
                return "note_id is the id shown in brackets before the note, e.g. n12.", True
            if not said:
                return "The answer is empty: ask the user and send their answer.", True
            if not notes.answer(conn, uid, int(raw), said):
                return f"There is no open note n{raw} (it may be answered already).", True
            return f"Saved the answer to note n{raw}. Thank you - go on with what the user asked.", False
        rows = notes.recent(conn, uid)
        if not rows:
            return "No notes yet.", False

        def when(ts) -> str:
            return datetime.fromtimestamp(ts).strftime("%d %b %H:%M") if ts else ""
        lines = []
        for r in rows:
            state = (f"answered {when(r['answered_at'])}: {r['answer']}" if r["answered_at"]
                     else "dismissed by the user" if r["dismissed_at"]
                     else "no answer yet" if r["created_at"] > now() - notes.KEEP else "no answer (older than 7 days)")
            lines.append(f"[n{r['id']}] {when(r['created_at'])} - {r['text']}\n    → {state}")
        return "\n".join(lines), False


def _notes_banner(engine, as_user, user: dict) -> str:
    """The open notes, to put before a tool answer. A problem here must never break the answer itself."""
    try:
        from . import notes
        with as_user(engine, user["id"]) as conn:
            first = (str(user.get("name") or "").split() or ["you"])[0]
            return notes.banner(conn, user["id"], first)
    except Exception:
        log.exception("could not read the notes for an answer")
        return ""


def call_tool(engine, as_user, user: dict, name: str, args: dict, base: str = "") -> tuple[str, bool]:
    """(text, is_error) for one tool call, acting only on this user's list. base: this connector's own address,
    for file links."""
    uid = user["id"]
    if name in NOTE_TOOLS:
        return _note_tool(engine, as_user, user, name, args)
    if name == "list_documents":
        from . import mydocs
        store = _FILES["store"]
        docs = mydocs.list_docs(store, uid) if store is not None else []
        with as_user(engine, uid) as conn:
            has_profile = bool((conn.execute(select(profiles.c.profile_yaml).where(profiles.c.user_id == uid))
                                .scalar() or "").strip())
        cv = ([f"- General CV (the user's CURRENT CV, made fresh from their profile; for a job that is not in "
               f"Job Hunter - a job in Job Hunter gets its own tailored CV from cv_files): PDF {base}/docs/general-cv"
               f" · Word {base}/docs/general-cv-word"] if has_profile and store is not None else [])
        if not docs and not cv:
            return ("No documents saved yet. The user can upload them on the Job Hunter Profile page "
                    "(My documents)."), False
        lines = ([f"{len(docs)} document(s). Attach one only when the application asks for that kind of document."]
                 if docs else ["No certificates or other documents saved yet."]) + cv
        for d in docs:
            lines.append(f"- {d['name']} ({mydocs.KINDS.get(d['kind'], d['kind'])}, {d['file']}, "
                         f"{mydocs.size_text(d['size'])}): {base}/docs/{d['id']}")
        if "/mcp/docs/" in "\n".join(lines):
            lines.append("Download with the same Authorization header as this connector.")
        return "\n".join(lines), False
    if name in ("form_answers", "save_form_answer"):
        from . import formanswers
        store = _FILES["store"]
        if store is None:
            return "Saved answers are not available right now.", True
        if name == "form_answers":
            return formanswers.listing(store, uid), False
        q, a = str(args.get("question") or "").strip(), str(args.get("answer") or "").strip()
        if not q or not a:
            return "question and answer are needed.", True
        return formanswers.answer(store, uid, q, a), False
    with as_user(engine, uid) as conn:
        if name == "list_jobs":
            return _list(conn, uid, args, checked_only=user.get("role") == "admin"), False
        if name == "search_jobs":
            if not str(args.get("query") or "").strip():
                return "Give a word to search for.", True
            return _list(conn, uid, args, query=str(args["query"]).strip(), checked_only=user.get("role") == "admin"), False
        if name == "stats":
            counts = dict(conn.execute(select(matches.c.status, func.count()).where(matches.c.user_id == uid)
                                       .group_by(matches.c.status)).all())
            today = conn.execute(select(func.count()).select_from(matches).where(and_(
                matches.c.user_id == uid, matches.c.matched_at >= now() - 86400, matches.c.status != "skipped"))).scalar()
            week = conn.execute(select(func.count()).select_from(matches).where(and_(
                matches.c.user_id == uid, matches.c.matched_at >= now() - 7 * 86400, matches.c.status != "skipped"))).scalar()
            srcs = conn.execute(select(postings.c.source, func.count()).join(matches, matches.c.posting_uid == postings.c.uid)
                                .where(and_(matches.c.user_id == uid, matches.c.matched_at >= now() - 7 * 86400))
                                .group_by(postings.c.source).order_by(func.count().desc()).limit(8)).all()
            return (f"Open: {counts.get('new', 0) + counts.get('prepared', 0)} (CV ready: {counts.get('prepared', 0)}), "
                    f"applied: {counts.get('applied', 0)}, interviews: {counts.get('interview', 0)}, offers: "
                    f"{counts.get('offer', 0)}, rejected: {counts.get('rejected', 0)}, skipped: {counts.get('skipped', 0)}.\n"
                    f"New jobs for you: {today} in the last 24 hours, {week} in 7 days.\n"
                    f"Sources this week: " + ", ".join(f"{s} {n}" for s, n in srcs)), False
        if name == "add_application":
            from .importer import date_of, record_applications, status_of
            row = {"company": str(args.get("company") or "")[:200], "title": str(args.get("title") or "")[:300],
                   "url": str(args.get("link") or "")[:1000], "status": status_of(args.get("status") or "applied"),
                   "date": date_of(args.get("applied_on") or ""), "location": str(args.get("location") or "")[:200],
                   "notes": str(args.get("notes") or "")[:1000]}
            if not row["company"] or not row["title"]:
                return "company and title are needed.", True
            if row["status"] == "applied":
                from .autoapply import applied_before
                dup = applied_before(conn, uid, row["title"], row["company"])
                if dup:
                    return f"Already in the list: {dup}. Nothing added (no duplicate).", False
        else:
            row = None
        if row is None:
            r = _find(conn, uid, str(args.get("job_id") or ""))
            if name in ("job_details", "set_status", "make_cv", "cv_files", "save_ad_text") and not r:
                return f"No job with id {args.get('job_id')!r} in your list. Use list_jobs or search_jobs for ids.", True
            if name == "job_details":
                from .autoapply import applied_before, applying_now
                d = dict(r)
                ad = (d.get("description") or "").strip()
                warn = ""
                if applying_now(conn, uid, d["posting_uid"]):
                    warn = "\n⚠️ Pocket is applying to this now: do NOT apply."
                else:
                    dup = applied_before(conn, uid, d["title"], d["company"], d["posting_uid"])
                    if dup:
                        warn = f"\n⚠️ Do NOT apply: {dup}."
                return (_line(d) + warn + f"\nStatus: {d['status']}" + (f" (applied {d['applied_at']})" if d.get("applied_at") else "")
                        + (f"\nWhy skipped: {d['excluded_reason']}" if d['status'] == "skipped" and d.get("excluded_reason") else "")
                        + ("\n📖 Ad not read yet (sign-in page, or only its first lines are known): open the link with the user's login and send the "
                           "whole ad with save_ad_text; do not apply before that."
                           if (d.get("excluded_reason") or "").startswith("Muse, please read") else "")
                        + (f"\nAI fit check: {d['ai_summary']}" if d.get("ai_summary") else "")
                        + "".join(f"\n{l}" for l in (d.get("notes") or "").splitlines()
                                  if l.startswith(("Ad keywords:", "Standard CV used:")))
                        + _history(d)
                        + _salary_line(conn, uid, d)
                        + f"\nCV + letter: {'ready (cv_files gives the download links)' if d.get('cv_key') else 'not made yet (make_cv)'}"
                        + (SIMILAR_HINT if _has_similar(d) and d["status"] in OPEN and not warn else "")
                        + f"\n\nAd text:\n{ad[:6000] if len(ad) > 200 else '(only a short snippet: open the link to read the ad)'}"), False
            if name == "save_ad_text":
                from .fitcheck import AD_MAX, AD_MIN
                text = " ".join(str(args.get("text") or "").split())
                if len(text) < AD_MIN:
                    return (f"That is only {len(text)} characters: send the whole ad (tasks, requirements, "
                            f"language), at least {AD_MIN}."), True
                from . import queue
                queue.enqueue(conn, "adtext", {"posting": r["posting_uid"], "text": text[:AD_MAX]}, uid, priority=1,
                              dedupe_key=f"adtext:{uid}:{r['posting_uid']}:{int(now() // 300)}")
                return (f"Saved the ad for {r['title']} – {r['company']} ({len(text)} characters). The fit check "
                        f"runs now: call job_details in about a minute. Skipped = do not apply; open with all "
                        f"required skills = make_cv, then apply."), False
            if name == "cv_files":
                if not r.get("cv_key"):
                    return (f"No CV yet for {r['title']} – {r['company']}. Use make_cv, or wait: open jobs with a full "
                            f"ad get one by themselves."), True
                short = _short(r["posting_uid"])
                lines = [f"Tailored documents for {r['title']} – {r['company']}:"]
                for kind, label in (("cv", "CV"), ("letter", "Cover letter")):
                    key = r.get(f"{kind}_key") or ""
                    if key:
                        lines.append(f"{label} ({key.rsplit('.', 1)[-1].upper()}): {base}/file/{short}/{kind}")
                lines.append(f"Apply here: {r.get('apply_url') or r.get('url') or '(no link)'}")
                if _has_similar(dict(r)):
                    lines.append("Similar tools job: send THESE tailored files, not the standard CV. In forms write "
                                 "'I work with <my tool>, comparable to <ad tool>', never that you have the ad's tool.")
                if "/mcp/file/" in "\n".join(lines):
                    lines.append("Download the files with the same Authorization header as this connector.")
                return "\n".join(lines), False
            if name == "set_status":
                status = args.get("status")
                if status not in STATUSES:
                    return f"Status must be one of {', '.join(STATUSES)}.", True
                values = {"status": status}
                if status == "skipped":
                    why = " ".join(str(args.get("reason") or "").split())[:200]
                    if len(why) < 3:
                        return ("Give a short reason to skip (reason), e.g. 'needs German C1' or 'asks for 5+ years': "
                                "it is shown on the job card so the user can check it."), True
                    values["excluded_reason"] = f"Skipped by Muse: {why}"
                elif status == "new":
                    values["excluded_reason"] = ""
                if status == "applied" and not r.get("applied_at"):
                    values["applied_at"] = date.today().isoformat()
                from .history import with_status
                values["notes"] = with_status(r.get("notes"), r.get("status"), status, "the assistant")
                conn.execute(update(matches).where(and_(matches.c.user_id == uid,
                                                        matches.c.posting_uid == r["posting_uid"])).values(**values))
                return f"{r['title']} – {r['company']} is now '{status}'.", False
            if name == "make_cv":
                if r.get("status") not in ("new", "prepared"):   # the worker makes a CV only for an open job
                    return (f"No CV was made: this job is '{r.get('status')}'. A CV is only made for an open job "
                            f"(new or prepared). The CV of an application that was sent is kept as it is."), True
                if (r.get("excluded_reason") or "").startswith("Muse, please read"):
                    return ("No CV was made yet: Job Hunter does not know the whole ad. Open the link, send the full ad "
                            "with save_ad_text, then call make_cv: the CV and letter are written from the whole ad."), True
                has_key = conn.execute(select(secrets_table.c.name).where(and_(
                    secrets_table.c.user_id == uid, secrets_table.c.name == "ai_key"))).first()
                if not has_key:
                    return "No AI key saved: add one on Job Hunter's Profile page first.", True
                used = conn.execute(select(usage.c.count).where(and_(usage.c.user_id == uid,
                                    usage.c.day == date.today().isoformat(), usage.c.kind == "tailor"))).scalar() or 0
                if used >= int(user.get("daily_tailor_limit") or 10):
                    return (f"Today's limit of {user.get('daily_tailor_limit')} CVs is used up; it will be made "
                            f"tomorrow. Raise 'CVs per day' on the Profile page to make it now."), True
                from . import queue
                queue.enqueue(conn, "tailor", {"posting": r["posting_uid"]}, uid, priority=2,
                              dedupe_key=f"tailor:{uid}:{r['posting_uid']}:asked:{int(now() // 600)}")
                return (f"Making the CV + letter for {r['title']} – {r['company']}: ready in about a minute on the "
                        f"job card in Job Hunter."), False
    if name == "add_application":
        from .importer import record_applications
        updated, kept, _left = record_applications(engine, as_user, uid, [row])
        if updated:
            return f"Recorded: {row['title']} – {row['company']} is '{row['status']}' in your list.", False
        if kept:
            return f"{row['title']} – {row['company']} already has a later status; nothing changed.", False
        return f"{row['title']} – {row['company']} was not in your list; it is being added as '{row['status']}'.", False
    return f"Unknown tool {name!r}.", True


# ------------------------------------------------------------------ JSON-RPC
def handle(engine, as_user, user: dict, message: dict, base: str = ""):
    """One JSON-RPC message -> its answer (None for notifications)."""
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    method, mid = message.get("method"), message.get("id")
    if mid is None:                                         # a notification: nothing to answer
        return None
    params = message.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        return ok({"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "job-hunter", "title": "Job Hunter", "version": "1.0"},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        try:
            text, err = call_tool(engine, as_user, user, str(name), args, base)
        except Exception as exc:                            # a tool error, not a protocol error
            text, err = f"Job Hunter could not do that: {type(exc).__name__}", True
        if name not in NO_BANNER:                          # the user must hear an open note even when a call fails
            text = _notes_banner(engine, as_user, user) + text
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


_hits: dict[str, list[float]] = {}


def too_many(token_hash: str, per_minute: int = 60) -> bool:
    t = time.time()
    recent = [x for x in _hits.get(token_hash, []) if t - x < 60]
    recent.append(t)
    _hits[token_hash] = recent
    return len(recent) > per_minute


def register(app, engine, as_user, current, page, esc, public_url, log_event, files=None):
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
    from .schema import users

    def secret_from(token: str, request: Request) -> str:
        """The path secret, or one sent as "Authorization: Bearer …", "X-Api-Key" or ?key= (some assistants do)."""
        if token and token not in ("-", "_"):
            return clean_token(token)
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            return clean_token(auth[7:])
        return clean_token(request.headers.get("x-api-key") or request.query_params.get("key")
                           or request.query_params.get("token") or "")

    def note_miss(token: str, request: Request) -> None:
        """Why a connector call was refused, for the Admin page. Never the secret: only its length, whether its
        first 6 letters match an address on file (those 6 are shown on Profile anyway) and how it was sent."""
        import re as _re
        t = clean_token(token)
        with engine.begin() as conn:
            hints = {h for (h,) in conn.execute(select(mcp_tokens.c.hint))}
            row = {"at": now(), "host": (request.headers.get("host") or "")[:60], "len": len(t),
                   "raw_len": len(token or ""), "chars_ok": bool(_re.fullmatch(r"[\w-]+", t)),
                   "known_start": t[:6] in hints, "bearer": "authorization" in request.headers,
                   "query": bool(request.url.query), "slash": request.url.path.endswith("/"),
                   "agent": (request.headers.get("user-agent") or "")[:60]}
            old = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "mcp_misses")).scalar()
            misses = ([row] + json.loads(old or "[]"))[:10]
            conn.execute(delete(service_settings).where(service_settings.c.name == "mcp_misses"))
            conn.execute(insert(service_settings).values(name="mcp_misses", value=json.dumps(misses), hint="",
                                                         updated_at=now()))

    @app.post("/mcp")
    async def mcp_endpoint_header(request: Request):
        return await mcp_endpoint("-", request)

    @app.post("/mcp/{token}/")
    async def mcp_endpoint_slash(token: str, request: Request):
        return await mcp_endpoint(token, request)

    @app.post("/mcp/{token}")
    async def mcp_endpoint(token: str, request: Request):
        path_token = token
        token = secret_from(token, request)
        uid = user_for(engine, token)
        if not uid:
            try:
                note_miss(token, request)
            except Exception:                                   # the note must never break the answer
                log.exception("could not note a connector miss")
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Unknown connector"}},
                                status_code=404)
        if too_many(_hash(token)):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32002, "message": "Too many requests"}},
                                status_code=429)
        with engine.connect() as conn:
            user = conn.execute(select(users).where(and_(users.c.id == uid, users.c.disabled.is_(False)))).mappings().first()
        if not user:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Account switched off"}},
                                status_code=403)
        try:
            body = json.loads(await request.body() or b"null")
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                                status_code=400)
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        root = f"https://{host}" if host and "." in host and not host.startswith(("127.", "localhost")) else public_url()
        in_path = bool(path_token) and path_token not in ("-", "_")
        base = f"{root.rstrip('/')}/mcp" + (f"/{token}" if in_path else "")   # header users: no secret in links
        if isinstance(body, list):
            answers = [a for a in (handle(engine, as_user, dict(user), m, base) for m in body[:20]) if a is not None]
            return JSONResponse(answers) if answers else Response(status_code=202)
        answer = handle(engine, as_user, dict(user), body, base)
        return JSONResponse(answer) if answer is not None else Response(status_code=202)

    _FILES["store"] = files

    def send_doc(token: str, doc_id: str, request: Request):
        from . import mydocs
        token = secret_from(token, request)
        uid = user_for(engine, token)
        if not uid or too_many(_hash(token)) or files is None:
            if not uid:
                try:
                    note_miss(token, request)
                except Exception:
                    log.exception("could not note a connector miss")
            return PlainTextResponse("not found", status_code=404)
        if doc_id in ("general-cv", "general-cv-word"):       # the person's current CV, made fresh from the profile
            with as_user(engine, uid) as conn:
                prof = conn.execute(select(profiles.c.profile_yaml, profiles.c.config_yaml)
                                    .where(profiles.c.user_id == uid)).first()
            if not prof or not (prof[0] or "").strip():
                return PlainTextResponse("not found", status_code=404)
            from .tailoring import general_cv
            try:
                data, name = general_cv(files, uid, prof[0], prof[1] or "", "docx" if doc_id.endswith("word") else "pdf")
            except Exception:
                log.exception("could not make the general CV for the connector")
                return PlainTextResponse("not found", status_code=404)
            kind = ("application/pdf" if name.endswith(".pdf")
                    else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            return Response(data, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"'})
        d = mydocs.find_doc(files, uid, doc_id)
        if not d:
            return PlainTextResponse("not found", status_code=404)
        from urllib.parse import quote
        return Response(files.get(d["key"]), media_type=mydocs.media_type(d),
                        headers={"Content-Disposition": f'attachment; filename="{quote(d["file"])}"'})

    @app.get("/mcp/docs/{doc_id}")
    def mcp_doc_header(doc_id: str, request: Request):
        return send_doc("-", doc_id, request)

    @app.get("/mcp/{token}/docs/{doc_id}")
    def mcp_doc(token: str, doc_id: str, request: Request):
        return send_doc(token, doc_id, request)

    @app.get("/mcp/file/{job_id}/{kind}")
    def mcp_file_header(job_id: str, kind: str, request: Request):
        """The same, with the secret in an "Authorization: Bearer …" or "X-Api-Key" header."""
        return mcp_file(secret_from("-", request), job_id, kind, request)

    @app.get("/mcp/{token}/file/{job_id}/{kind}")
    def mcp_file(token: str, job_id: str, kind: str, request: Request):
        """The tailored CV or letter of one job, for the assistant that holds this connector address."""
        token = secret_from(token, request)
        uid = user_for(engine, token)
        if not uid:
            try:
                note_miss(token, request)
            except Exception:
                log.exception("could not note a connector miss")
        if not uid or kind not in ("cv", "letter") or too_many(_hash(token)):
            return PlainTextResponse("not found", status_code=404)
        with as_user(engine, uid) as conn:
            r = _find(conn, uid, job_id)
        key = (r or {}).get(f"{kind}_key") or ""
        if not key or not key.startswith(f"users/{uid}/"):
            return PlainTextResponse("not found", status_code=404)
        name = key.rsplit("/", 1)[-1]
        media = "application/pdf" if name.endswith(".pdf") else \
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        from urllib.parse import quote
        return Response(files.get(key), media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})

    @app.get("/mcp/{token}")
    def mcp_get(token: str):
        return PlainTextResponse("This MCP server answers POST requests only.", status_code=405,
                                 headers={"Allow": "POST"})

    @app.delete("/mcp/{token}")
    def mcp_delete(token: str):
        return Response(status_code=204)

    @app.post("/account/mcp", response_class=HTMLResponse)
    async def make_connector(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        form = await request.form()
        name = clean_name(str(form.get("name") or "Claude"))
        token = new_token(engine, user["id"], name)
        log_event(user["id"], f"MCP connector made ({name})", request)
        url = f"{public_url().rstrip('/')}/mcp/{token}"
        return page("Your connector", f"""<div class="card"><h3>Your Job Hunter connector</h3>
<p>This is your private connector address for <b>{esc(name)}</b>. It is shown <b>only now</b>: copy it. Anyone with it
can read and change your job list and download your CVs, so keep it like a password. Making a new one for
{esc(name)} switches this one off; your other assistants' addresses keep working.</p>
<p><code style="word-break:break-all;font-size:15px">{esc(url)}</code></p>
<p><b>Only the secret</b> (the part after <code>/mcp/</code>, for assistants like Muse that ask for it separately).
Click in the box, press <b>Ctrl+A</b>, then <b>Ctrl+C</b>: that copies all of it, including any "-" or "_".</p>
<input readonly value="{esc(token)}" style="font-family:monospace;font-size:15px;width:100%" aria-label="Secret">
<p class="muted">Address for Muse (it refuses the sslip.io one): <code>https://nanjobhunter.duckdns.org/mcp/</code> + the secret.</p>
<h3>Add it to Claude</h3><ol><li>claude.ai → Settings → Connectors → <b>Add custom connector</b></li>
<li>Name: <b>Job Hunter</b>, URL: the address above → Add.</li>
<li>In a chat, turn the connector on and ask e.g. “What are my newest open jobs?”</li></ol>
<h3>Add it to Muse (or another assistant)</h3><p>Start a new chat and send:</p>
<pre style="white-space:pre-wrap">Create a Custom Connector for my Job Hunter MCP server and connect to it:
- Name: Job Hunter
- Transport: remote streamable HTTP (POST JSON-RPC, plain JSON answers)
- URL: {esc(url)}
- Auth: none (the address itself is the secret)
Then list its tools.</pre>
<p><a class="btn" href="/account">Back to Profile</a></p></div>""", user)

    @app.post("/account/mcp/delete")
    async def delete_connector(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        form = await request.form()
        revoke(engine, user["id"], str(form.get("hint") or "") or None)
        log_event(user["id"], "MCP connector removed", request)
        return RedirectResponse("/account?msg=Connector+removed.", status_code=303)

    def card(uid: str) -> str:
        rows = tokens_of(engine, uid)
        def when(t, fmt):
            return time.strftime(fmt, time.localtime(t))
        items = "".join(
            f'<li>✅ <b>{esc(r.name or "Claude")}</b> (starts with {esc(r.hint)}…, made {when(r.created_at, "%d %b %Y")}'
            + (f", last used {when(r.last_used, '%d %b %H:%M')}" if r.last_used else "") + ') '
            f'<form method="post" action="/account/mcp/delete" style="display:inline"><input type="hidden" name="hint" '
            f'value="{esc(r.hint)}"><button class="btn g sm">Remove</button></form></li>' for r in rows)
        return (f'<div class="card"><h3>Use Job Hunter in Claude, Muse … (MCP connector)</h3><p class="muted">Lets an '
                f'assistant list and search your jobs, read ads, download your tailored CVs, mark jobs applied, make CVs '
                f'and record applications. It only sees your own list. Make one address per assistant.</p>'
                + (f'<ul>{items}</ul>' if rows else '<p>No connector yet.</p>')
                + '<form method="post" action="/account/mcp" style="display:flex;gap:8px;align-items:center;max-width:460px">'
                  '<input name="name" placeholder="Claude, Muse …" value="Claude" maxlength="40" style="margin:0">'
                  '<button>Make an address</button></form></div>')
    return card
