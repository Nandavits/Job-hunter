"""Job Hunter as an MCP server: Claude (or any MCP client, e.g. Muse or Jako) can read and work on YOUR job list.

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

from fastapi import Request
from sqlalchemy import and_, delete, func, insert, or_, select, update

from .schema import matches, mcp_tokens, now, postings, secrets_table, usage

PROTOCOL = "2025-06-18"
STATUSES = ["new", "prepared", "applied", "interview", "offer", "rejected", "skipped"]
OPEN = ("new", "prepared")
INSTRUCTIONS = ("Job Hunter: the user's own job list (jobs found for them, scored against their CV). Use list_jobs or "
                "search_jobs to find jobs, job_details before giving advice on one, set_status after they applied, "
                "make_cv for a tailored CV + cover letter, add_application for jobs applied to elsewhere, and stats "
                "for numbers. Job ids are the short ids shown in lists.")

TOOLS = [
    {"name": "list_jobs", "description": "List jobs in the user's Job Hunter list, best or newest first.",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["open", "all"] + STATUSES, "default": "open",
                    "description": "open = new + CV prepared (not applied yet)"},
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
    {"name": "set_status", "description": "Change a job's status, e.g. to applied after the user applied.",
     "inputSchema": {"type": "object", "required": ["job_id", "status"], "properties": {
         "job_id": {"type": "string"},
         "status": {"type": "string", "enum": ["applied", "interview", "offer", "rejected", "skipped", "new"]}}}},
    {"name": "make_cv", "description": "Make a tailored CV and cover letter for a job (uses the user's own AI key and "
                                       "their daily CV limit). Ready in about a minute on the job card.",
     "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}}}},
    {"name": "add_application", "description": "Record an application made outside Job Hunter (e.g. on a company "
                                               "site or by another assistant). Adds the job if it is not in the list.",
     "inputSchema": {"type": "object", "required": ["company", "title"], "properties": {
         "company": {"type": "string"}, "title": {"type": "string"}, "link": {"type": "string"},
         "status": {"type": "string", "enum": ["applied", "interview", "offer", "rejected"], "default": "applied"},
         "applied_on": {"type": "string", "description": "YYYY-MM-DD, default today"},
         "location": {"type": "string"}, "notes": {"type": "string"}}}},
    {"name": "stats", "description": "The user's numbers: open, applied, interviews, rejected, skipped, new jobs "
                                     "today and this week, and where they came from.",
     "inputSchema": {"type": "object", "properties": {}}},
]


# ------------------------------------------------------------------ tokens
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(engine, uid: str) -> str:
    """A fresh connector token for this user (any older one stops working)."""
    token = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        conn.execute(delete(mcp_tokens).where(mcp_tokens.c.user_id == uid))
        conn.execute(insert(mcp_tokens).values(token_hash=_hash(token), user_id=uid, created_at=now(), hint=token[:6]))
    return token


def revoke(engine, uid: str) -> None:
    with engine.begin() as conn:
        conn.execute(delete(mcp_tokens).where(mcp_tokens.c.user_id == uid))


def token_info(engine, uid: str):
    with engine.connect() as conn:
        return conn.execute(select(mcp_tokens.c.hint, mcp_tokens.c.created_at, mcp_tokens.c.last_used)
                            .where(mcp_tokens.c.user_id == uid)).first()


def user_for(engine, token: str) -> str | None:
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
    return conn.execute(select(m.posting_uid, m.status, m.score, m.excluded_reason, m.ai_summary, m.cv_key,
                               m.letter_key, m.applied_at, p.company, p.title, p.location, p.url, p.apply_url,
                               p.description, p.posted_at, p.source)
                        .join(postings, p.uid == m.posting_uid)
                        .where(and_(m.user_id == user_id, m.posting_uid.like(f"{job_id}%")))).mappings().first()


def _line(r) -> str:
    when = (r.get("posted_at") or "")[:10] or "date unknown"
    note = "" if len(r.get("description") or "") > 200 else " · ad not checked"
    return (f"[{_short(r['posting_uid'])}] {r['title']} – {r['company']} ({r['location'] or '?'}) · score {r['score']} · "
            f"{r['status']} · posted {when}{note}\n  {r.get('apply_url') or r.get('url') or ''}")


def _list(conn, user_id: str, args: dict, query: str = "") -> str:
    m, p = matches.c, postings.c
    q = (select(m.posting_uid, m.status, m.score, p.company, p.title, p.location, p.url, p.apply_url, p.posted_at,
                p.description, p.collected_at)
         .join(postings, p.uid == m.posting_uid).where(m.user_id == user_id))
    status = args.get("status") or ("all" if query else "open")
    if status == "open":
        q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False)))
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
    if not rows:
        return "No jobs found." + (" Try status 'all'." if status == "open" and not query else "")
    head = f"{len(rows)} job(s){' matching ' + repr(query) if query else ''} ({status}):"
    return head + "\n" + "\n".join(_line(r) for r in rows)


def call_tool(engine, as_user, user: dict, name: str, args: dict) -> tuple[str, bool]:
    """(text, is_error) for one tool call, acting only on this user's list."""
    uid = user["id"]
    with as_user(engine, uid) as conn:
        if name == "list_jobs":
            return _list(conn, uid, args), False
        if name == "search_jobs":
            if not str(args.get("query") or "").strip():
                return "Give a word to search for.", True
            return _list(conn, uid, args, query=str(args["query"]).strip()), False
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
        else:
            row = None
        if row is None:
            r = _find(conn, uid, str(args.get("job_id") or ""))
            if name in ("job_details", "set_status", "make_cv") and not r:
                return f"No job with id {args.get('job_id')!r} in your list. Use list_jobs or search_jobs for ids.", True
            if name == "job_details":
                d = dict(r)
                ad = (d.get("description") or "").strip()
                return (_line(d) + f"\nStatus: {d['status']}" + (f" (applied {d['applied_at']})" if d.get("applied_at") else "")
                        + (f"\nWhy skipped: {d['excluded_reason']}" if d['status'] == "skipped" and d.get("excluded_reason") else "")
                        + (f"\nAI fit check: {d['ai_summary']}" if d.get("ai_summary") else "")
                        + f"\nCV + letter: {'ready on the job card' if d.get('cv_key') else 'not made yet (make_cv)'}"
                        + f"\n\nAd text:\n{ad[:6000] if len(ad) > 200 else '(only a short snippet: open the link to read the ad)'}"), False
            if name == "set_status":
                status = args.get("status")
                if status not in STATUSES:
                    return f"Status must be one of {', '.join(STATUSES)}.", True
                values = {"status": status}
                if status == "applied" and not r.get("applied_at"):
                    values["applied_at"] = date.today().isoformat()
                conn.execute(update(matches).where(and_(matches.c.user_id == uid,
                                                        matches.c.posting_uid == r["posting_uid"])).values(**values))
                return f"{r['title']} – {r['company']} is now '{status}'.", False
            if name == "make_cv":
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
        updated, kept, left = record_applications(engine, as_user, uid, [row])
        if updated:
            return f"Recorded: {row['title']} – {row['company']} is '{row['status']}' in your list.", False
        if kept:
            return f"{row['title']} – {row['company']} already has a later status; nothing changed.", False
        return f"{row['title']} – {row['company']} was not in your list; it is being added as '{row['status']}'.", False
    return f"Unknown tool {name!r}.", True


# ------------------------------------------------------------------ JSON-RPC
def handle(engine, as_user, user: dict, message: dict):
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
            text, err = call_tool(engine, as_user, user, str(name), args)
        except Exception as exc:                            # a tool error, not a protocol error
            text, err = f"Job Hunter could not do that: {type(exc).__name__}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


_hits: dict[str, list[float]] = {}


def too_many(token_hash: str, per_minute: int = 60) -> bool:
    t = time.time()
    recent = [x for x in _hits.get(token_hash, []) if t - x < 60]
    recent.append(t)
    _hits[token_hash] = recent
    return len(recent) > per_minute


def register(app, engine, as_user, current, page, esc, public_url, log_event):
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
    from .schema import users

    @app.post("/mcp/{token}")
    async def mcp_endpoint(token: str, request: Request):
        uid = user_for(engine, token)
        if not uid:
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
        if isinstance(body, list):
            answers = [a for a in (handle(engine, as_user, dict(user), m) for m in body[:20]) if a is not None]
            return JSONResponse(answers) if answers else Response(status_code=202)
        answer = handle(engine, as_user, dict(user), body)
        return JSONResponse(answer) if answer is not None else Response(status_code=202)

    @app.get("/mcp/{token}")
    def mcp_get(token: str):
        return PlainTextResponse("This MCP server answers POST requests only.", status_code=405,
                                 headers={"Allow": "POST"})

    @app.delete("/mcp/{token}")
    def mcp_delete(token: str):
        return Response(status_code=204)

    @app.post("/account/mcp", response_class=HTMLResponse)
    def make_connector(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        token = new_token(engine, user["id"])
        log_event(user["id"], "MCP connector made", request)
        url = f"{public_url().rstrip('/')}/mcp/{token}"
        return page("Your connector", f"""<div class="card"><h3>Your Job Hunter connector</h3>
<p>This is your private connector address. It is shown <b>only now</b>: copy it. Anyone with it can read and change
your job list, so keep it like a password. Make a new one any time (the old one stops working).</p>
<p><code style="word-break:break-all;font-size:15px">{esc(url)}</code></p>
<h3>Add it to Claude</h3><ol><li>claude.ai → Settings → Connectors → <b>Add custom connector</b></li>
<li>Name: <b>Job Hunter</b>, URL: the address above → Add.</li>
<li>In a chat, turn the connector on and ask e.g. “What are my newest open jobs?”</li></ol>
<p class="muted">Other assistants that support MCP (Streamable HTTP) use the same address.</p>
<p><a class="btn" href="/account">Back to Profile</a></p></div>""", user)

    @app.post("/account/mcp/delete")
    def delete_connector(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        revoke(engine, user["id"])
        log_event(user["id"], "MCP connector removed", request)
        return RedirectResponse("/account?msg=Connector+removed.", status_code=303)

    def card(uid: str) -> str:
        info = token_info(engine, uid)
        state = (f"✅ Active (starts with {esc(info.hint)}…, made {time.strftime('%d %b %Y', time.localtime(info.created_at))}"
                 + (f", last used {time.strftime('%d %b %H:%M', time.localtime(info.last_used))}" if info.last_used else "")
                 + ")") if info else "No connector yet."
        return (f'<div class="card"><h3>Use Job Hunter in Claude (MCP connector)</h3><p class="muted">Lets Claude or another '
                f'MCP assistant list and search your jobs, read ads, mark jobs applied, make CVs and record applications. '
                f'It only sees your own list.</p><p>{state}</p>'
                f'<form method="post" action="/account/mcp" style="display:inline"><button>'
                f'{"Make a new connector address" if info else "Make my connector address"}</button></form> '
                + ('<form method="post" action="/account/mcp/delete" style="display:inline"><button class="btn g">'
                   'Remove connector</button></form>' if info else "") + '</div>')
    return card
