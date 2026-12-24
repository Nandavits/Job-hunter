"""The web app for many users. Stateless: run 2-4 copies behind the load balancer; any copy can answer any
request, because sessions are signed cookies, data is in PostgreSQL and files are in file storage.

Heavy work (searching, scoring, writing CVs) never happens here: a click only puts a task in the queue.
"""

import html
import json
import logging
import os
import re
import time
from datetime import date, timedelta
from urllib.parse import quote, urlparse

from sqlalchemy import and_, case, delete, func, insert, or_, select, text, update

from . import auth, queue
from .files import make_files
from .schema import (as_user, audit, database_url, invites, service_settings, login_attempts, make_engine, matches, now, postings, profiles,
                     secrets_table, tasks, usage, users)
from .security import (SESSION_DAYS, SecretBox, check_password, hash_password, key_hint, make_session, new_id,
                       password_problem, sign, unsign)
from .tailoring import profile_ok

log = logging.getLogger("jobhunter")
COOKIE = "jh"
STATUSES = ["new", "prepared", "applied", "interview", "offer", "rejected", "skipped"]
OPEN = ("new", "prepared")
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[a-z]{2,}$", re.I)

REPORTED_EXPIRED = "job closed (you reported it expired)"
AGES = {"24h": 1, "3d": 3, "7d": 7}
SOURCE_NAMES = {"arbeitsagentur": "Arbeitsagentur", "arbeitnow": "Arbeitnow", "englishjobs": "englishjobs.de",
                "email": "Job alert email", "berlinstartupjobs": "Berlin Startup Jobs", "jobicy": "Jobicy",
                "himalayas": "Himalayas", "remoteok": "Remote OK", "workingnomads": "Working Nomads",
                "hn": "Hacker News", "databerlin": "Data Berlin", "greenhouse": "Greenhouse (company site)",
                "lever": "Lever (company site)", "ashby": "Ashby (company site)", "personio": "Personio (company site)",
                "smartrecruiters": "SmartRecruiters (company site)", "workday": "Workday (company site)",
                "successfactors": "SuccessFactors (company site)", "recruitee": "Recruitee (company site)",
                "teamtailor": "Teamtailor (company site)", "workable": "Workable (company site)",
                "amazon": "Amazon jobs", "import": "Your import",
                "adzuna": "Adzuna", "jooble": "Jooble"}


def source_name(s: str) -> str:
    return SOURCE_NAMES.get(s, s)


def _parse_when(text: str):
    """(timestamp, has_time) of a posted date: '2026-12-11T03:23:07+00:00' or '2026-12-11'."""
    from datetime import datetime, timezone
    text = (text or "").strip()
    if not text:
        return None, False
    try:
        if len(text) > 10:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d.timestamp(), True
        return datetime.strptime(text[:10], "%Y-%m-%d").timestamp(), False
    except ValueError:
        return None, False


def posted_ts(posted_at: str, collected_at: float | None) -> float:
    ts, _ = _parse_when(posted_at)
    return ts if ts is not None else (collected_at or 0)


# Job sites whose date is the day THEY listed the job, often days after the company posted it.
LISTING_DATE_SOURCES = {"englishjobs": "englishjobs.de"}


def posted_label(posted_at: str, collected_at: float | None, source: str = "") -> tuple[str, bool, bool]:
    """('Posted 5h ago', fresh (<24h), the ad's own date?) for a card."""
    if source in LISTING_DATE_SOURCES and posted_at:
        ts, _ = _parse_when(posted_at)
        if ts is not None:
            days = (date.today() - date.fromtimestamp(ts)).days
            when = {0: "today", 1: "yesterday"}.get(days, f"{days} days ago")
            return f"Listed on {LISTING_DATE_SOURCES[source]} {when} · {posted_at[:10]}", False, False
    ts, has_time = _parse_when(posted_at)
    word = "Posted"
    if ts is None:
        if not collected_at:
            return "", False, False
        ts, has_time, word = collected_at, True, "Found"
    if has_time:
        hours = max(0, int((time.time() - ts) // 3600))
        if hours < 48:
            return f"{word} {hours}h ago" if hours else f"{word} just now", hours < 24, word == "Posted"
        return f"{word} {hours // 24} days ago · {time.strftime('%Y-%m-%d', time.localtime(ts))}", False, word == "Posted"
    days = (date.today() - date.fromtimestamp(ts)).days
    label = {0: "today", 1: "yesterday"}.get(days, f"{days} days ago")
    return f"Posted {label} · {posted_at[:10]}", days <= 0, True
MAX_PHOTO_BYTES = 8 * 1024 * 1024


def photo_key(uid: str) -> str:
    return f"users/{uid}/photo/cv.jpg"            # own folder, so delete_prefix removes it


def clean_photo(data: bytes) -> bytes:
    """Any JPG/PNG upload -> a plain JPEG (EXIF incl. GPS dropped, turned upright, at most 1200 px)."""
    import io
    from PIL import Image, ImageOps
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("The photo is too big (max 8 MB).")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("JPEG", "PNG"):
                raise ValueError("Please upload a JPG or PNG photo.")
            im = ImageOps.exif_transpose(im).convert("RGB")
    except ValueError:
        raise
    except Exception:
        raise ValueError("That file is not a photo Job Hunter can read. Use JPG or PNG.")
    if im.size[0] < 150 or im.size[1] < 150:
        raise ValueError("The photo is too small. Use one at least 300 pixels wide.")
    im.thumbnail((1200, 1600))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92)
    return out.getvalue()


MAX_MAILBOXES = 3
MAILBOX_SLOTS = ["mailbox", "mailbox2", "mailbox3"]          # user_secrets names: one Gmail each

STYLE = """<style>
:root{--bg:#0b0b0c;--panel:#151517;--panel2:#1b1b1e;--line:#2a2a2e;--text:#f2f2f2;--muted:#a3a3a8;
--gold:#d4af37;--gold2:#f1d27a;--good:#7cc49a;--bad:#e5766d;--warn:#e8a33d}
*{box-sizing:border-box}
body{font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;margin:0;color:var(--text);background:var(--bg);min-height:100vh}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);
padding:0 28px;height:58px;display:flex;gap:6px;align-items:center}
header .logo{display:flex;align-items:center;gap:10px;margin-right:22px;color:var(--gold);font-weight:700;font-size:17px;
letter-spacing:.05em;text-decoration:none}
header .logo i{width:30px;height:30px;border-radius:8px;background:var(--gold);color:#111;display:grid;place-items:center;
font-style:normal;font-size:13px;font-weight:800}
header nav{display:flex;gap:4px;margin-right:auto}
header nav a{color:var(--text);text-decoration:none;padding:7px 12px;border-radius:8px;font-size:14px}
header nav a:hover{color:var(--gold2);background:var(--panel)}
header .who{color:var(--muted);font-size:13px;margin-right:10px}header form{margin:0}
main{max-width:1180px;margin:28px auto 60px;padding:0 20px}
h1{font-size:24px;margin:0 0 4px;color:var(--gold)}h3{margin:0 0 10px;font-size:16px;color:var(--gold2)}
.sub{color:var(--muted);margin:0 0 20px}.sub b{color:var(--text)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:20px;margin:0 0 16px}
.narrow{max-width:440px;margin:70px auto}
input,textarea,select{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;font:inherit;
margin:4px 0 12px;background:#0f0f11;color:var(--text)}
input:focus,textarea:focus,select:focus{outline:0;border-color:var(--gold);box-shadow:0 0 0 3px rgba(212,175,55,.18)}
textarea{font:13px/1.45 ui-monospace,Consolas,monospace;min-height:320px}
button,.btn{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;background:var(--gold);color:#111;
border:1px solid transparent;border-radius:8px;font:600 14px/1.2 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
cursor:pointer;text-decoration:none;white-space:nowrap}
button:hover,.btn:hover{background:var(--gold2);text-decoration:none}
.btn.g{background:transparent;color:var(--text);border-color:var(--line)}.btn.g:hover{border-color:var(--gold);color:var(--gold2);background:transparent}
.btn.sm{padding:6px 10px;font-size:13px}.btn.red,button.red{background:var(--bad);color:#111}
table{width:100%;border-collapse:collapse}td,th{padding:10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-size:13px}
.muted{color:var(--muted);font-size:13px}
.err{background:#2a1510;border:1px solid #8a3b1f;color:#f3b4a3;padding:11px 14px;border-radius:8px;margin-bottom:14px}
.ok{background:#1d1a10;border:1px solid #4a3f17;color:var(--gold2);padding:11px 14px;border-radius:8px;margin-bottom:14px}
a{color:var(--gold2);text-decoration:none}a:hover{text-decoration:underline}
code{color:var(--gold2)}
.pill{display:inline-block;background:var(--line);color:var(--text);border-radius:999px;padding:1px 9px;font-size:12px;font-weight:600}
.tabs{display:flex;flex-wrap:wrap;gap:6px;padding:8px;background:var(--panel);border:1px solid var(--line);border-radius:12px;margin:0 0 14px}
.tabs a{color:var(--text);padding:7px 12px;border-radius:8px;font-size:14px}
.tabs a:hover{background:var(--panel2);text-decoration:none}.tabs a.on{background:var(--gold);color:#111;font-weight:600}
.tabs a.on .pill{background:#111;color:var(--gold2)}
.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;margin:0 0 16px}.filters>div{display:flex;flex-direction:column}
.filters label{font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px}
.filters select{width:auto;min-width:160px;margin:4px 0 0}
.jobs{display:grid;gap:10px}
.job{display:grid;grid-template-columns:64px 1fr auto;gap:16px;align-items:start;background:var(--panel);
border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.job:hover{border-color:#4a3f17}
.score{width:52px;height:52px;border-radius:10px;display:grid;place-items:center;font-weight:800;font-size:18px;
background:#1d1a10;color:var(--gold2);border:1px solid #4a3f17}
.score.mid{background:#17171a;color:var(--gold);border-color:var(--line)}.score.lo{background:#17171a;color:var(--muted);border-color:var(--line)}
.job .title{font-weight:650;font-size:16px;color:var(--text)}.job .title:hover{color:var(--gold2)}
.job .meta{color:var(--muted);font-size:13px;margin:2px 0 6px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0}
.chip{font-size:12px;padding:2px 9px;border-radius:999px;background:var(--panel2);color:var(--muted);border:1px solid var(--line);font-weight:600}
.chip.de{color:var(--warn);border-color:#4a3a17}.chip.en{color:var(--good);border-color:#24402f}.chip.in{color:var(--gold2);border-color:#4a3f17}
.why{font-size:13px;color:#cfcfd4;background:#0f0f11;border-left:3px solid var(--gold);padding:6px 10px;border-radius:6px;margin-top:6px}
.actions{display:flex;flex-direction:column;gap:8px;align-items:stretch;min-width:170px}
.actions form{display:flex;gap:6px;margin:0}.actions select{margin:0;padding:6px 8px;font-size:13px}
.empty{text-align:center;padding:48px 20px;color:var(--muted)}
@media(max-width:760px){header{padding:0 12px;gap:2px}header .who{display:none}header nav a{padding:6px 7px;font-size:13px;white-space:nowrap}
header .logo{margin-right:6px;white-space:nowrap;font-size:15px}header .logo i{width:26px;height:26px}
.job{grid-template-columns:52px 1fr}.actions{grid-column:1/-1;flex-direction:row;flex-wrap:wrap}main{padding:0 12px}}
.imp summary{cursor:pointer;color:var(--gold2);font-weight:600}.imp form{margin-top:10px}
.chip.fresh{background:rgba(212,175,55,.22);border-color:var(--gold);color:var(--gold2);font-weight:700}.chip.src{opacity:.85}
.chip.warn{border-color:#e5a54b;color:#f3c37a}
</style>"""


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


def safe_link(url: str) -> str:
    return url if (url or "").startswith(("https://", "http://")) else "#"


def pocket_user(user: dict | None) -> bool:
    """Pocket (automatic applying, its logins and reports) belongs to the owner of this Job Hunter (the admin).
    Other users never see it: not in the menu, not on their profile, and its pages send them home."""
    return bool(user) and user.get("role") == "admin"


def page(title: str, body: str, user: dict | None = None) -> str:
    nav = ""
    if user:
        admin = '<a href="/admin">Admin</a>' if user["role"] == "admin" else ""
        pocket_nav = '<a href="/applications">Applied by Pocket</a>' if pocket_user(user) else ""
        if user["role"] == "admin" and os.environ.get("JAKO_PUBLIC_URL"):
            admin += '<a href="/jako">Pocket</a>'
        nav = (f'<header><a class="logo" href="/"><i>JH</i>Job Hunter</a><nav><a href="/">My jobs</a>'
               f'<a href="/stats">Stats</a>{pocket_nav}<a href="/account">Profile &amp; key</a>{admin}</nav><span class="who">{esc(user["email"])}</span>'
               f'<form method="post" action="/logout"><button class="btn g sm">Sign out</button></form></header>')
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{esc(title)} – Job Hunter</title>{STYLE}<script src='/app.js' defer></script></head>"
            f"<body>{nav}<main>{body}</main></body></html>")


def create_app(engine=None, files=None, box=None, http=None):
    from fastapi import FastAPI, File, Form, Request, UploadFile
    from . import mydocs
    from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

    engine = engine or make_engine(database_url(app=True))
    files = files or make_files()
    box = box or SecretBox()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    secure_cookies = auth.public_url().startswith("https://")
    signup_mode = os.environ.get("MULTI_SIGNUP", "invite").lower()          # invite | open | closed

    # ------------------------------------------------------------------ plumbing
    @app.middleware("http")
    async def headers(request: Request, call_next):
        # The MCP connector is called by Claude's servers (no Origin header) and is protected by its own secret
        # token, not by the login cookie, so the same-page check that stops cross-site forms does not apply to it.
        is_mcp = request.url.path == "/mcp" or request.url.path.startswith("/mcp/")
        if request.method == "POST" and not is_mcp and not request.url.path.startswith("/auth/google") \
                and not same_origin(request):
            return PlainTextResponse("This form must be sent from Job Hunter's own page.", status_code=403)
        resp = await call_next(request)
        resp.headers.update({
            "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                       "form-action 'self' https://accounts.google.com; frame-ancestors 'none'",
            "X-Served-By": os.environ.get("HOSTNAME", "api"),      # shows the load balancer at work
        })
        if secure_cookies:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    def same_origin(request: Request) -> bool:
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if not origin:
            return False
        o = urlparse(origin)
        mine = {urlparse(auth.public_url()).netloc, request.headers.get("host", "")}
        return o.scheme in ("http", "https") and o.netloc in mine

    def client_ip(request: Request) -> str:
        if os.environ.get("MULTI_TRUST_PROXY"):
            return request.headers.get("x-real-ip") or request.headers.get("cf-connecting-ip") or "?"
        return request.client.host if request.client else "?"

    def blocked(keys: list[str], tries: int = 8, window: int = 900) -> bool:
        """Too many failed sign-ins for this IP or email (shared by all API copies through the database)."""
        with engine.begin() as conn:
            conn.execute(delete(login_attempts).where(login_attempts.c.at < now() - 86400))
            for key in keys:
                n = conn.execute(select(func.count()).where(and_(login_attempts.c.key == key,
                                                                 login_attempts.c.at > now() - window))).scalar()
                if n >= tries:
                    return True
        return False

    def failed(keys: list[str]) -> None:
        with engine.begin() as conn:
            for key in keys:
                conn.execute(insert(login_attempts).values(key=key, at=now()))

    def log_event(user_id: str, action: str, request: Request | None = None, detail: str = "") -> None:
        with engine.begin() as conn:
            conn.execute(insert(audit).values(user_id=user_id, action=action, detail=detail[:500],
                                              ip=client_ip(request) if request else "", at=now()))

    def current(request: Request) -> dict | None:
        data = unsign(request.cookies.get(COOKIE), "session")
        if not data:
            return None
        with engine.connect() as conn:
            row = conn.execute(select(users).where(users.c.id == data["u"])).mappings().first()
        if not row or row["disabled"] or row["session_version"] != data["v"] or not row["email_verified"]:
            return None
        return dict(row)

    def signed_in(request: Request, user: dict, to: str = "/") -> RedirectResponse:
        resp = RedirectResponse(to, status_code=303)
        resp.set_cookie(COOKIE, make_session(user["id"], user["session_version"]), max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=secure_cookies)
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == user["id"]).values(last_login=now()))
        log_event(user["id"], "login", request)
        return resp

    def go_login(msg: str = "") -> RedirectResponse:
        return RedirectResponse("/login" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)

    def find_user(**where) -> dict | None:
        (col, value), = where.items()
        with engine.connect() as conn:
            row = conn.execute(select(users).where(users.c[col] == value)).mappings().first()
        return dict(row) if row else None

    def create_user(email: str, name: str = "", password: str = "", google_sub: str | None = None,
                    verified: bool = False) -> dict:
        uid = new_id()
        with engine.begin() as conn:
            conn.execute(insert(users).values(
                id=uid, email=email, name=name, password_hash=hash_password(password) if password else "",
                google_sub=google_sub, email_verified=verified, role="user", session_version=1, region="germany",
                matched_upto=0, daily_tailor_limit=int(os.environ.get("MULTI_DAILY_CVS", "10")), disabled=False,
                created_at=now()))
        return find_user(id=uid)

    def service_mailbox() -> tuple[str, str]:
        """(address, app password) the service sends from, as set on the admin page; ("", "") if none."""
        import json as _json
        with engine.connect() as conn:
            sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "mailbox")).scalar()
        if not sealed:
            return "", ""
        try:
            data = _json.loads(box.open(sealed))
            return data["address"], data["password"]
        except Exception:
            return "", ""

    def mail(to: str, subject: str, body: str) -> bool:
        return auth.send_mail(to, subject, body, *service_mailbox())

    def send_verify(user: dict) -> None:
        token = sign({"u": user["id"], "e": user["email"]}, "verify", 3 * 86400)
        mail(user["email"], "Confirm your Job Hunter account",
                       f"Hello,\n\nplease confirm your email address for Job Hunter:\n"
                       f"{auth.public_url()}/verify?t={token}\n\nThe link works for 3 days. "
                       f"If you did not sign up, ignore this email.\n")

    # ------------------------------------------------------------------ single-use invites
    def code_hash(code: str) -> str:
        import hashlib
        return hashlib.sha256(code.strip().encode()).hexdigest()

    def invite_ok(code: str, email: str) -> bool:
        """The code exists, is unused, not expired, and (if it names an email) belongs to this email."""
        if not code.strip():
            return False
        with engine.connect() as conn:
            row = conn.execute(select(invites.c.email, invites.c.expires_at, invites.c.used_at)
                               .where(invites.c.code_hash == code_hash(code))).first()
        return bool(row) and row.used_at is None and row.expires_at > now() and \
            (not row.email or row.email == email.strip().lower())

    def invite_for_email(code: str, email: str) -> bool:
        """The invite names this exact email (it was sent to that inbox), so the email needs no confirming."""
        with engine.connect() as conn:
            row = conn.execute(select(invites.c.email).where(invites.c.code_hash == code_hash(code))).first()
        return bool(row and row.email and row.email == email.strip().lower())

    def use_invite(code: str, email: str) -> bool:
        """Spend the code (atomic: two people sending it at the same moment, only one gets in)."""
        with engine.begin() as conn:
            done = conn.execute(update(invites).where(and_(
                invites.c.code_hash == code_hash(code), invites.c.used_at.is_(None), invites.c.expires_at > now()))
                .values(used_at=now(), used_by=email.strip().lower()))
        return done.rowcount == 1

    # ------------------------------------------------------------------ health (load balancer checks these)
    @app.get("/healthz")
    def healthz():
        return PlainTextResponse("ok")

    @app.get("/readyz")
    def readyz():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return PlainTextResponse("ready")
        except Exception:
            return PlainTextResponse("database unreachable", status_code=503)

    # ------------------------------------------------------------------ sign in / sign up
    def login_form(msg: str = "", err: str = "") -> str:
        google = ('<p><a class="btn g" style="width:100%;text-align:center" href="/auth/google">'
                  'Continue with Google</a></p><p class="muted" style="text-align:center">or</p>'
                  if auth.google_enabled() else "")
        signup = '<a href="/signup">Create an account</a> · ' if signup_mode != "closed" else ""
        return page("Sign in", f"""<div class="card narrow"><h2>Sign in</h2>
          {f'<div class="ok">{esc(msg)}</div>' if msg else ''}{f'<div class="err">{esc(err)}</div>' if err else ''}
          {google}<form method="post" action="/login"><label>Email<input name="email" type="email" required autocomplete="email"></label>
          <label>Password<input name="password" type="password" required autocomplete="current-password"></label>
          <button style="width:100%">Sign in</button></form>
          <p class="muted">{signup}<a href="/forgot">Forgot password?</a></p></div>""")

    @app.get("/login", response_class=HTMLResponse)
    def login_page(msg: str = ""):
        return login_form(msg=msg)

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, email: str = Form(...), password: str = Form(...)):
        email = email.strip().lower()
        keys = [f"ip:{client_ip(request)}", f"email:{email}"]
        if blocked(keys):
            return HTMLResponse(login_form(err="Too many attempts. Please wait 15 minutes."), status_code=429)
        user = find_user(email=email)
        if not user or not user["password_hash"] or not check_password(password, user["password_hash"]):
            failed(keys)
            if user and not user["password_hash"] and user["google_sub"]:
                return HTMLResponse(login_form(err="This account signs in with Google."), status_code=401)
            return HTMLResponse(login_form(err="Email or password is wrong."), status_code=401)
        if user["disabled"]:
            return HTMLResponse(login_form(err="This account is switched off. Ask the admin."), status_code=403)
        if not user["email_verified"]:
            send_verify(user)
            return HTMLResponse(login_form(err="Please confirm your email first: we just sent the link again."),
                                status_code=403)
        if user["password_hash"].startswith("pbkdf2$"):          # imported account: upgrade to scrypt now
            with engine.begin() as conn:
                conn.execute(update(users).where(users.c.id == user["id"]).values(password_hash=hash_password(password)))
        return signed_in(request, user)

    def signup_form(err: str = "", email: str = "", code: str = "") -> str:
        invite = (f'<label>Invite code<input name="invite" required autocomplete="off" value="{esc(code)}"></label>'
                  if signup_mode == "invite" else "")
        google = ('<p><a class="btn g" style="width:100%;text-align:center" href="/auth/google">Sign up with Google'
                  '</a></p><p class="muted" style="text-align:center">or with email</p>' if auth.google_enabled() else "")
        return page("Create account", f"""<div class="card narrow"><h2>Create your account</h2>
          {f'<div class="err">{esc(err)}</div>' if err else ''}{google}
          <form method="post" action="/signup">{invite}<label>Name<input name="name" autocomplete="name"></label>
          <label>Email<input name="email" type="email" required value="{esc(email)}" autocomplete="email"></label>
          <label>Password (10+ characters)<input name="password" type="password" required minlength="10" autocomplete="new-password"></label>
          <button style="width:100%">Create account</button></form><p class="muted"><a href="/login">I have an account</a></p></div>""")

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page(invite: str = ""):
        if signup_mode == "closed":
            return go_login("New accounts are not open right now.")
        return signup_form(code=invite[:64])

    @app.post("/signup", response_class=HTMLResponse)
    def signup(request: Request, email: str = Form(...), password: str = Form(...), name: str = Form(""),
               invite: str = Form("")):
        email = email.strip().lower()
        if signup_mode == "closed":
            return go_login()
        if blocked([f"signup:{client_ip(request)}"], tries=10, window=3600):
            return HTMLResponse(signup_form("Too many sign-ups from here. Try later."), status_code=429)
        failed([f"signup:{client_ip(request)}"])                   # counts every sign-up, not only failed ones
        if signup_mode == "invite" and not invite_ok(invite, email):
            return HTMLResponse(signup_form("This invite code is not valid: it may be used already, expired, "
                                            "or meant for another email address.", email), status_code=400)
        if not EMAIL.match(email):
            return HTMLResponse(signup_form("Please enter a valid email address.", email), status_code=400)
        problem = password_problem(password, email)
        if problem:
            return HTMLResponse(signup_form(problem, email), status_code=400)
        user = find_user(email=email)
        if user is None:
            proven = signup_mode == "invite" and invite_for_email(invite, email)
            if signup_mode == "invite" and not use_invite(invite, email):
                return HTMLResponse(signup_form("This invite code was just used.", email), status_code=400)
            user = create_user(email, name.strip()[:100], password, verified=proven)
            log_event(user["id"], "signup", request)
            if proven:                       # the invite went to this very email: that already proves it
                return signed_in(request, user, "/account?welcome=1")
            send_verify(user)
        elif not user["email_verified"]:
            send_verify(user)
        # the same answer whether or not the email had an account (nobody can probe who uses Job Hunter)
        return go_login(f"Almost done: we sent a confirmation link to {email}.")

    @app.get("/verify")
    def verify(request: Request, t: str = ""):
        data = unsign(t, "verify")
        user = find_user(id=data["u"]) if data else None
        if not user or user["email"] != data["e"]:
            return go_login("That link is not valid any more. Sign in to get a new one.")
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == user["id"]).values(email_verified=True))
        log_event(user["id"], "email verified", request)
        return signed_in(request, {**user, "email_verified": True}, "/account?welcome=1")

    @app.get("/forgot", response_class=HTMLResponse)
    def forgot_page():
        return page("Forgot password", """<div class="card narrow"><h2>Reset your password</h2>
          <form method="post" action="/forgot"><label>Email<input name="email" type="email" required></label>
          <button style="width:100%">Send me a link</button></form></div>""")

    @app.post("/forgot")
    def forgot(request: Request, email: str = Form(...)):
        email = email.strip().lower()
        if not blocked([f"forgot:{client_ip(request)}"], tries=5, window=3600):
            failed([f"forgot:{client_ip(request)}"])
            user = find_user(email=email)
            if user and not user["disabled"]:
                token = sign({"u": user["id"], "v": user["session_version"]}, "reset", 3600)
                mail(email, "Reset your Job Hunter password",
                               f"Hello,\n\nset a new password here (works for 1 hour, once):\n"
                               f"{auth.public_url()}/reset?t={token}\n\nIf you did not ask for this, ignore it.\n")
        return go_login("If that email has an account, a reset link is on its way.")

    @app.get("/reset", response_class=HTMLResponse)
    def reset_page(t: str = "", err: str = ""):
        return page("New password", f"""<div class="card narrow"><h2>Choose a new password</h2>
          {f'<div class="err">{esc(err)}</div>' if err else ''}
          <form method="post" action="/reset"><input type="hidden" name="t" value="{esc(t)}">
          <label>New password (10+ characters)<input name="password" type="password" required minlength="10" autocomplete="new-password"></label>
          <button style="width:100%">Save</button></form></div>""")

    @app.post("/reset")
    def reset(request: Request, t: str = Form(...), password: str = Form(...)):
        data = unsign(t, "reset")
        user = find_user(id=data["u"]) if data else None
        if not user or user["session_version"] != data["v"]:           # used once already, or old
            return go_login("That link is not valid any more. Ask for a new one.")
        problem = password_problem(password, user["email"])
        if problem:
            return RedirectResponse(f"/reset?t={quote(t)}&err={quote(problem)}", status_code=303)
        with engine.begin() as conn:                                    # new version: old sessions end
            conn.execute(update(users).where(users.c.id == user["id"]).values(
                password_hash=hash_password(password), session_version=user["session_version"] + 1,
                email_verified=True))
        log_event(user["id"], "password reset", request)
        return go_login("Password changed. Please sign in.")

    @app.api_route("/logout", methods=["GET", "POST"])
    def logout():
        resp = go_login("Signed out.")
        resp.delete_cookie(COOKIE)
        return resp

    @app.post("/logout-everywhere")
    def logout_everywhere(request: Request):
        user = current(request)
        if user:
            with engine.begin() as conn:
                conn.execute(update(users).where(users.c.id == user["id"])
                             .values(session_version=users.c.session_version + 1))
            log_event(user["id"], "signed out everywhere", request)
        return logout()

    # ------------------------------------------------------------------ Google sign-in
    @app.get("/auth/google")
    def google_start():
        if not auth.google_enabled():
            return go_login("Google sign-in is not set up yet.")
        url, kept = auth.google_start()
        resp = RedirectResponse(url, status_code=303)
        resp.set_cookie("jh_oauth", sign(kept, "oauth", 600), max_age=600, httponly=True, samesite="lax",
                        secure=secure_cookies)
        return resp

    @app.get("/auth/google/callback")
    def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        kept = unsign(request.cookies.get("jh_oauth"), "oauth")
        if error or not code or not kept or state != kept.get("state"):
            return go_login("Google sign-in was cancelled or took too long. Please try again.")
        try:
            who = auth.google_finish(code, kept, http=http)
        except Exception as exc:
            log.warning("Google sign-in failed: %s", exc)
            return go_login("Google sign-in did not work. Please try again.")
        user = find_user(google_sub=who["sub"]) or find_user(email=who["email"])
        if user:
            if user["disabled"]:
                return go_login("This account is switched off. Ask the admin.")
            if not user["google_sub"]:                                   # same verified email: link the two
                with engine.begin() as conn:
                    conn.execute(update(users).where(users.c.id == user["id"])
                                 .values(google_sub=who["sub"], email_verified=True))
                user = {**user, "google_sub": who["sub"], "email_verified": True}
            resp = signed_in(request, user)
        elif signup_mode == "open":
            user = create_user(who["email"], who["name"], google_sub=who["sub"], verified=True)
            log_event(user["id"], "signup (Google)", request)
            resp = signed_in(request, user, "/account?welcome=1")
        elif signup_mode == "invite":
            resp = RedirectResponse("/signup/google", status_code=303)
            resp.set_cookie("jh_pending", sign(who, "pending", 900), max_age=900, httponly=True, samesite="lax",
                            secure=secure_cookies)
        else:
            resp = go_login("New accounts are not open right now.")
        resp.delete_cookie("jh_oauth")
        return resp

    @app.get("/signup/google", response_class=HTMLResponse)
    def google_invite_page(request: Request, err: str = ""):
        who = unsign(request.cookies.get("jh_pending"), "pending")
        if not who:
            return go_login("Please start the Google sign-in again.")
        return page("One more step", f"""<div class="card narrow"><h2>Welcome, {esc(who.get('name') or who['email'])}</h2>
          {f'<div class="err">{esc(err)}</div>' if err else ''}<p>Job Hunter is invite-only. Enter your invite code to
          create the account for <b>{esc(who['email'])}</b>.</p><form method="post" action="/signup/google">
          <label>Invite code<input name="invite" required autocomplete="off"></label><button style="width:100%">Create account</button></form></div>""")

    @app.post("/signup/google")
    def google_invite(request: Request, invite: str = Form(...)):
        who = unsign(request.cookies.get("jh_pending"), "pending")
        if not who:
            return go_login("Please start the Google sign-in again.")
        if blocked([f"invite:{client_ip(request)}"], tries=8):
            return go_login("Too many attempts. Please wait 15 minutes.")
        if not invite_ok(invite, who["email"]):
            failed([f"invite:{client_ip(request)}"])
            return RedirectResponse("/signup/google?err=" + quote("This invite code is not valid."), status_code=303)
        user = find_user(google_sub=who["sub"]) or find_user(email=who["email"])
        if not user:
            if not use_invite(invite, who["email"]):
                return RedirectResponse("/signup/google?err=" + quote("This invite code was just used."),
                                        status_code=303)
            user = create_user(who["email"], who.get("name", ""), google_sub=who["sub"], verified=True)
        log_event(user["id"], "signup (Google)", request)
        resp = signed_in(request, user, "/account?welcome=1")
        resp.delete_cookie("jh_pending")
        return resp

    # ------------------------------------------------------------------ my jobs
    @app.get("/app.js")
    def app_js():
        """The page's only script (a separate file, so the strict security policy can stay on)."""
        js = ("document.querySelectorAll('select[data-auto]').forEach(function(s){"
              "s.addEventListener('change',function(){s.form.submit()})});"
              "document.querySelectorAll('[data-save]').forEach(function(b){b.style.display='none'});")
        return Response(js, media_type="application/javascript", headers={"Cache-Control": "max-age=300"})

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, show: str = "open", country: str = "all", lang: str = "all", source: str = "all",
             age: str = "all", sort: str = "new", msg: str = "", err: str = ""):
        user = current(request)
        if not user:
            return go_login()
        uid = user["id"]
        country = country if country in ("all", "germany", "india") else "all"
        lang = lang if lang in ("all", "en", "de") else "all"
        age = age if age in AGES else "all"
        sort = sort if sort in ("new", "score") else "new"
        source = source if re.fullmatch(r"[a-z0-9_]{1,30}", source or "") else "all"
        m, p = matches.c, postings.c
        with as_user(engine, uid) as conn:
            per_status = dict(conn.execute(select(m.status, func.count()).join(postings, p.uid == m.posting_uid)
                                           .where(and_(m.user_id == uid, (p.closed.is_(False)) | m.status.notin_(OPEN)))
                                           .group_by(m.status)).all())
            q = (select(m.posting_uid, m.score, m.status, m.excluded_reason, m.matched_skills, m.cv_key, m.letter_key,
                        m.ai_summary, m.german_required, m.notes,
                        p.company, p.title, p.location, p.url, p.apply_url, p.posted_at, p.region, p.language,
                        p.collected_at, p.source, p.sources, p.via, func.length(p.description).label("adlen"))
                 .join(postings, postings.c.uid == m.posting_uid).where(m.user_id == uid))
            checked_only = pocket_user(user)        # Pocket's owner: Open = ads that were read and fit-checked
            short_ad = or_(func.length(func.coalesce(p.description, "")) <= 200,
                           func.coalesce(m.ai_summary, "") == "")          # not read, or not fit-checked yet
            unchecked_n = conn.execute(select(func.count()).select_from(matches).join(postings, p.uid == m.posting_uid)
                                       .where(and_(m.user_id == uid, m.status.in_(OPEN), p.closed.is_(False),
                                                   short_ad))).scalar() if checked_only else 0
            if show == "open":
                q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False), ~short_ad if checked_only else True))
            elif show == "unchecked":
                q = q.where(and_(m.status.in_(OPEN), p.closed.is_(False), short_ad))
            elif show in STATUSES:
                q = q.where(m.status == show)
            if country != "all":
                q = q.where(p.region == country)
            if lang != "all":
                q = q.where(func.coalesce(p.language, "en") == lang)
            if source != "all":
                q = q.where((p.source == source) | p.sources.like(f"%{source}%"))
            if age != "all":
                day = (date.today() - timedelta(days=AGES[age])).isoformat()
                q = q.where(or_(p.posted_at >= day, and_(func.coalesce(p.posted_at, "") == "",
                                                          p.collected_at >= now() - AGES[age] * 86400 - 86400)))
            order = [p.collected_at.desc(), m.score.desc()] if sort == "new" else [m.score.desc(), p.seq.desc()]
            rows = conn.execute(q.order_by(*order).limit(300)).mappings().all()
            if sort == "new":                            # newest posting first (found time when no date given)
                rows = sorted(rows, key=lambda r: -posted_ts(r["posted_at"], r["collected_at"]))
            my_sources = sorted({s for r in conn.execute(select(p.sources, p.source).join(
                matches, m.posting_uid == p.uid).where(and_(m.user_id == uid, m.status.in_(OPEN)))).all()
                for s in (r.sources or r.source or "").split(",") if s})
            waiting = conn.execute(select(tasks.c.kind, func.count()).where(and_(
                tasks.c.user_id == uid, tasks.c.status.in_(["queued", "running"]))).group_by(tasks.c.kind)).all()
            making = {json.loads(r[0] or "{}").get("posting") for r in conn.execute(select(tasks.c.payload).where(and_(
                tasks.c.user_id == uid, tasks.c.kind == "tailor", tasks.c.status.in_(["queued", "running"]))))}
            has_profile = conn.execute(select(func.length(func.coalesce(profiles.c.profile_yaml, "")))
                                       .where(profiles.c.user_id == uid)).scalar() or 0
        keep = "".join(f"&{k}={v}" for k, v in (("country", country), ("lang", lang), ("source", source),
                                                     ("age", age)) if v != "all") + ("&sort=score" if sort == "score" else "")
        tabs = "".join(
            f'<a class="{"on" if s == show else ""}" href="/?show={s}{keep}">{label} <span class="pill">{n}</span></a>'
            for s, label, n in [("open", "Open", sum(per_status.get(x, 0) for x in OPEN) - unchecked_n)] +
            ([("unchecked", "Being checked", unchecked_n)] if unchecked_n else []) +
            [(s, s.capitalize(), per_status.get(s, 0)) for s in STATUSES[2:]])

        def options(current_value, pairs):
            return "".join(f'<option value="{v}" {"selected" if v == current_value else ""}>{t}</option>' for v, t in pairs)
        filters = (f'<form class="filters" method="get" action="/"><input type="hidden" name="show" value="{esc(show)}">'
                   f'<div><label>Country</label><select name="country" data-auto>'
                   f'{options(country, [("all", "All countries"), ("germany", "Germany"), ("india", "India")])}</select></div>'
                   f'<div><label>Ad language</label><select name="lang" data-auto>'
                   f'{options(lang, [("all", "All languages"), ("en", "English"), ("de", "German")])}</select></div>'
                   f'<div><label>Posted</label><select name="age" data-auto>'
                   f'{options(age, [("all", "Any time"), ("24h", "Last 24 hours"), ("3d", "Last 3 days"), ("7d", "Last 7 days")])}</select></div>'
                   f'<div><label>Source</label><select name="source" data-auto>'
                   f'{options(source, [("all", "All sources")] + [(s, source_name(s)) for s in my_sources])}</select></div>'
                   f'<div><label>Sort</label><select name="sort" data-auto>'
                   f'{options(sort, [("new", "Newest first"), ("score", "Best match first")])}</select></div>'
                   f'<button class="btn g" data-save>Filter</button>'
                   f'{"<a class=\"btn g\" href=\"/?show=" + esc(show) + "\">Clear</a>" if keep else ""}</form>')
        notes = []
        if has_profile < 20:
            notes.append('<div class="err">Add your profile first: <a href="/account">Profile &amp; key</a>. '
                         'The search starts within 30 minutes after that.</div>')
        if msg:
            notes.append(f'<div class="ok">{esc(msg[:300])}</div>')
        if err:
            more = ' <a href="/account">Profile &amp; key</a>' if re.search(r"key|limit|profile", err, re.I) else ""
            notes.append(f'<div class="err">{esc(err[:300])}{more}</div>')
        names = {"import": "adding your imported applications", "tailor": "CVs + letters being made", "fitcheck": "AI reading job ads", "match": "matching new jobs",
                 "collect": "searching job sites"}
        if waiting:
            notes.append('<div class="ok">Working for you: ' + ", ".join(f"{names.get(k, k)} ({n})" for k, n in waiting) + "</div>")
        cards = []
        for r in rows:
            score = r["score"] or 0
            level = "hi" if score >= 75 else "mid" if score >= 55 else "lo"
            link = esc(safe_link(r["apply_url"] or r["url"]))
            docs = "".join(f'<a class="btn g sm" href="/jobs/{esc(r["posting_uid"])}/file/{k}">📄 {label}</a>'
                           for k, label in (("cv", "CV"), ("letter", "Letter")) if r[f"{k}_key"])
            make = ("" if r["status"] not in OPEN else
                    '<span class="btn g sm" style="cursor:default">⏳ Being made…</span>' if r["posting_uid"] in making else
                    f'<form method="post" action="/jobs/{esc(r["posting_uid"])}/prepare">'
                    f'<button class="btn g sm" title="Write them again from your current profile">'
                    f'{"↻ Remake with my latest profile" if docs else "✨ Make CV + letter"}</button></form>')
            choose = "".join(f'<option {"selected" if s_ == r["status"] else ""}>{s_}</option>' for s_ in STATUSES)
            reason = r["excluded_reason"] or r["ai_summary"] or ""
            why = f'<div class="why">{esc(reason)}</div>' if reason else ""
            kw = next((l for l in (r["notes"] or "").splitlines() if l.startswith(("Ad keywords:", "Standard CV used:"))), "")
            if kw and r["cv_key"]:                    # what the tailored CV covers of the ad's keywords
                why += f'<div class="why" style="color:#9ad">{esc(kw)}</div>'

            india = (r["region"] or "germany") == "india"
            chips = [f'<span class="chip {"in" if india else ""}">{"India" if india else "Germany"}</span>',
                     f'<span class="chip {"de" if r["language"] == "de" else "en"}">'
                     f'{"German ad" if r["language"] == "de" else "English ad"}</span>']
            if r["german_required"]:
                chips.append('<span class="chip de">German required</span>')
            if (r["adlen"] or 0) <= 200 and r["status"] in OPEN:
                chips.append('<span class="chip warn" title="Only a short snippet of this ad could be read, so '
                             'skills, experience and German were not checked: open the job to judge it">'
                             'Not checked – open the ad</span>')
            when, fresh, exact = posted_label(r["posted_at"], r["collected_at"], r["source"])
            if when:                                     # every card has a date: posted, else first found
                tip = "" if exact else (' title="The day this site listed it; the company may have posted it '
                                        'earlier (open the job to see)"' if r["source"] in LISTING_DATE_SOURCES else
                                        ' title="The ad gives no date: this is when Job Hunter first found it"')
                chips.append(f'<span class="chip{" fresh" if fresh else ""}"{tip}>{esc(when)}</span>')
            srcs = [s for s in (r["sources"] or r["source"] or "").split(",") if s]
            if srcs and srcs[0] == "email":
                from .stats import source_label
                first = source_label("email", r["url"], source_name, r["via"] or "")
                chips.append(f'<span class="chip src">{esc(first)}{f" +{len(srcs) - 1}" if len(srcs) > 1 else ""}</span>')
                srcs = []
            if srcs:
                chips.append(f'<span class="chip src" title="Found on: {esc(", ".join(source_name(s) for s in srcs))}">'
                             f'{esc(source_name(srcs[0]))}{f" +{len(srcs) - 1}" if len(srcs) > 1 else ""}</span>')
            expired = (f'<form method="post" action="/jobs/{esc(r["posting_uid"])}/expired">'
                       f'<button class="btn g sm" title="The job page says it is closed or no longer found: '
                       f'take it off the list">✕ Expired</button></form>') if r["status"] in OPEN else ""
            cards.append(f"""<div class="job"><div class="score {level}">{score}</div>
              <div><a class="title" href="{link}" target="_blank" rel="noopener noreferrer">{esc(r['title'])}</a>
              <div class="meta">{esc(r['company'])} · {esc(r['location'])}</div>
              <div class="chips">{"".join(chips)}</div>{why}</div>
              <div class="actions"><a class="btn" href="{link}" target="_blank" rel="noopener noreferrer">Open job ↗</a>
              {docs}{make}
              <form method="post" action="/jobs/{esc(r['posting_uid'])}/status">
              <select name="status" data-auto aria-label="Status">{choose}</select>
              <button class="btn g sm" data-save>Save</button></form>{expired}</div></div>""")
        importer = ('<details class="card imp"><summary>⬆ Import applications (Excel or CSV)</summary>'
                    '<p class="muted">Applied somewhere else, or through Muse? Upload the list and Job Hunter marks '
                    'those jobs with their status, adding the ones it has not seen. Columns it understands: '
                    '<b>Company, Job title, Link, Status, Applied on</b> (Location and Notes optional). '
                    '<a href="/import/template.csv">Download an example file</a>.</p>'
                    '<form method="post" action="/import" enctype="multipart/form-data">'
                    '<input type="file" name="file" accept=".xlsx,.xlsm,.csv" required>'
                    '<button>Import</button></form></details>')
        jobs = (f'<div class="jobs">{"".join(cards)}</div>' if cards else
                '<div class="card empty">No jobs match these filters yet.</div>')
        head = (f'<h1>My jobs</h1><p class="sub">{len(rows)} shown · best matches first · '
                f'click <b>Open job</b> to apply on the company\'s page</p>')
        return page("My jobs", f'{head}{"".join(notes)}<div class="tabs">{tabs}</div>{filters}{importer}{jobs}', user)

    @app.get("/import/template.csv")
    def import_template(request: Request):
        from .importer import TEMPLATE
        if not current(request):
            return go_login()
        return Response(TEMPLATE, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="applications-template.csv"'})

    @app.post("/import")
    async def import_applications(request: Request, file: UploadFile = File(...)):
        from .importer import ImportError_, read_rows, record_applications
        user = current(request)
        if not user:
            return go_login()
        uid = user["id"]
        try:
            rows = read_rows(file.filename or "", await file.read(6 * 1024 * 1024))
        except ImportError_ as exc:
            return RedirectResponse("/?show=applied&err=" + quote(str(exc)), status_code=303)
        p, m = postings.c, matches.c
        updated, kept, left = record_applications(engine, as_user, uid, rows)
        log_event(uid, "applications imported", request, f"{len(rows)} rows")
        parts = [f"{len(rows)} applications read", f"{updated} jobs in your list updated"]
        if left:
            parts.append(f"{len(left)} jobs Job Hunter had not seen are being added (about a minute)")
        if kept:
            parts.append(f"{kept} kept their later status (e.g. interview)")
        return RedirectResponse("/?show=applied&msg=" + quote(". ".join(parts) + "."), status_code=303)

    @app.post("/jobs/{posting}/status")
    def set_status(request: Request, posting: str, status: str = Form(...)):
        user = current(request)
        if not user:
            return go_login()
        if status not in STATUSES:
            return PlainTextResponse("unknown status", status_code=400)
        values = {"status": status}
        if status == "skipped":
            values["excluded_reason"] = "skipped by you"
        elif status == "new":
            values["excluded_reason"] = ""
        from .history import with_status
        with as_user(engine, user["id"]) as conn:
            mine = and_(matches.c.user_id == user["id"], matches.c.posting_uid == posting)
            before = conn.execute(select(matches.c.status, matches.c.notes, matches.c.applied_at).where(mine)).first()
            if status == "applied" and not (before and before[2]):     # set back to 'applied': keep the real day
                values["applied_at"] = date.today().isoformat()
            if before:                                       # who changed it and when, for "why is this an interview?"
                values["notes"] = with_status(before[1], before[0], status, "you on the website")
            conn.execute(update(matches).where(mine).values(**values))
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    @app.post("/jobs/{posting}/expired")
    def report_expired(request: Request, posting: str):
        """You opened the job and it is gone: off your list now, off everybody's open list in a moment."""
        user = current(request)
        if not user:
            return go_login()
        with as_user(engine, user["id"]) as conn:
            changed = conn.execute(update(matches).where(and_(
                matches.c.user_id == user["id"], matches.c.posting_uid == posting, matches.c.status.in_(OPEN)))
                .values(status="skipped", excluded_reason=REPORTED_EXPIRED)).rowcount
            if changed:
                queue.enqueue(conn, "close", {"posting": posting}, user["id"], priority=3,
                              dedupe_key=f"close:{posting}")
        back = request.headers.get("referer") or "/"
        return RedirectResponse(back if back.startswith(auth.public_url()) or back.startswith("/") else "/",
                                status_code=303)

    @app.post("/jobs/{posting}/prepare")
    def prepare(request: Request, posting: str):
        user = current(request)
        if not user:
            return go_login()
        with as_user(engine, user["id"]) as conn:
            mine = conn.execute(select(matches.c.status).where(and_(
                matches.c.user_id == user["id"], matches.c.posting_uid == posting))).first()
            has_key = conn.execute(select(secrets_table.c.name).where(and_(
                secrets_table.c.user_id == user["id"], secrets_table.c.name == "ai_key"))).first()
            if mine and has_key and mine[0] not in ("new", "prepared"):   # you asked for it: open the job again
                conn.execute(update(matches).where(and_(matches.c.user_id == user["id"],
                                                        matches.c.posting_uid == posting)).values(status="new"))
            if mine and has_key:
                queue.enqueue(conn, "tailor", {"posting": posting}, user["id"], priority=2,   # you asked: first
                              dedupe_key=f"tailor:{user['id']}:{posting}:asked:{int(now() // 600)}")
        if not has_key:
            return RedirectResponse("/account?need=key", status_code=303)
        with as_user(engine, user["id"]) as conn:          # usage is per-user (row-level security)
            used = conn.execute(select(usage.c.count).where(and_(usage.c.user_id == user["id"],
                                usage.c.day == date.today().isoformat(), usage.c.kind == "tailor"))).scalar() or 0
        if used >= user["daily_tailor_limit"]:
            msg = (f"Today's limit of {user['daily_tailor_limit']} CVs is used up, so this one waits until tomorrow. "
                   "To make it now, raise \"CVs per day\" on Profile & key.")
            return RedirectResponse("/?err=" + quote(msg), status_code=303)
        return RedirectResponse("/?msg=" + quote("Making your CV and letter: ready in about a minute. "
                                                 "Refresh the page to see them."), status_code=303)

    @app.get("/jobs/{posting}/file/{kind}")
    def download(request: Request, posting: str, kind: str):
        user = current(request)
        if not user:
            return go_login()
        if kind not in ("cv", "letter"):
            return PlainTextResponse("not found", status_code=404)
        with as_user(engine, user["id"]) as conn:
            key = conn.execute(select(matches.c[f"{kind}_key"]).where(and_(
                matches.c.user_id == user["id"], matches.c.posting_uid == posting))).scalar()
        if not key or not key.startswith(f"users/{user['id']}/"):
            return PlainTextResponse("not found", status_code=404)
        name = key.rsplit("/", 1)[-1]
        kind_type = "application/pdf" if name.endswith(".pdf") else \
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return Response(files.get(key), media_type=kind_type,
                        headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})

    # ------------------------------------------------------------------ profile, key, data
    def example_profile() -> str:
        from ..config import ROOT
        try:
            return (ROOT / "config" / "profile.example.yaml").read_text(encoding="utf-8")
        except OSError:
            return "personal:\n  first_name: \n  last_name: \n"

    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request, msg: str = "", err: str = "", welcome: str = "", need: str = ""):
        user = current(request)
        if not user:
            return go_login()
        uid = user["id"]
        with as_user(engine, uid) as conn:
            prof = conn.execute(select(profiles).where(profiles.c.user_id == uid)).mappings().first()
            hint = conn.execute(select(secrets_table.c.hint).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name == "ai_key"))).scalar()
            boxes = conn.execute(select(secrets_table.c.name, secrets_table.c.hint).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name.like("mailbox%")))
                .order_by(secrets_table.c.name)).all()
            used = conn.execute(select(usage.c.count).where(and_(usage.c.user_id == uid,
                                usage.c.day == date.today().isoformat(), usage.c.kind == "tailor"))).scalar() or 0
            wa_hint = conn.execute(select(secrets_table.c.hint).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name == "callmebot"))).scalar() or ""
            tg_hint = conn.execute(select(secrets_table.c.hint).where(and_(
                secrets_table.c.user_id == uid, secrets_table.c.name == "telegram"))).scalar() or ""
        has_photo = files.exists(photo_key(uid))
        profile_text = prof["profile_yaml"] if prof and prof["profile_yaml"] else example_profile()
        config_text = prof["config_yaml"] if prof else ""
        top = []
        if welcome:
            top.append('<div class="ok">Welcome! Fill in your profile and add your own AI key; '
                       'the job search then runs for you every 30 minutes.</div>')
        if need == "key":
            top.append('<div class="err">CVs and letters are written with your own AI key. Add it below.</div>')
        if msg:
            top.append(f'<div class="ok">{esc(msg)}</div>')
        if err:
            top.append(f'<div class="err">{esc(err)}</div>')
        regions = "".join(f'<option value="{r}" {"selected" if user["region"] == r else ""}>{label}</option>'
                          for r, label in (("germany", "Germany"), ("india", "India"), ("germany,india", "Germany and India")))
        pocket_cards = "" if not pocket_user(user) else f"""
          <div class="card"><h3>Pocket applies for me</h3>
          <p class="muted">At 8, 13 and 18 o'clock Pocket takes your open jobs (newest first), reads the full ad, runs the
          fit check, makes the tailored CV and letter only for jobs that fit, fills the form and sends it. It only ticks
          "process my data for this application"; never newsletters or talent pools. A CAPTCHA, a sign-in or a question
          it cannot answer from your facts: it stops and lists the job for you. Report by email and on
          <a href="/applications">Applied by Pocket</a>. Uses your AI key (about 10-30 cents per application).</p>
          <form method="post" action="/account/autoapply" style="display:flex;gap:8px;align-items:center">
          <input type="hidden" name="on" value="{'' if user.get('autoapply') else '1'}">
          <span>{'✅ On' if user.get('autoapply') else 'Off'}</span>
          <button class="btn {'g ' if user.get('autoapply') else ''}sm">{'Switch off' if user.get('autoapply') else 'Switch on'}</button></form></div>
          <div class="card"><h3>Telegram reports</h3>
          <p class="muted">A short message after each of Pocket's runs. 1) In Telegram, open @BotFather, send /newbot and
          follow it; it gives you a token. 2) Paste the token here and save. 3) Send your new bot "hi", then click
          'Find my chat'. {'✅ ' + esc(tg_hint) + '.' if tg_hint == 'connected' else ('Waiting for your "hi".' if tg_hint else 'Not set up.')}</p>
          <form method="post" action="/account/telegram" autocomplete="off" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <input name="token" type="password" placeholder="bot token from @BotFather" autocomplete="new-password" style="margin:0;max-width:300px">
          <button class="btn sm">Save bot</button></form>
          {'<form method="post" action="/account/telegram/find"><button class="btn g sm">Find my chat</button></form>' if tg_hint and tg_hint != 'connected' else ''}</div>
          <div class="card"><h3>WhatsApp reports (CallMeBot)</h3>
          <p class="muted">A short message after each of Pocket's runs. Set up once: save the bot number from callmebot.com
          in your phone, send it "I allow callmebot to send me messages", then enter your number and the key it replies
          with. {'✅ Set up for ' + esc(wa_hint) + '.' if wa_hint else 'Not set up.'}</p>
          <form method="post" action="/account/whatsapp" autocomplete="off" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <input name="phone" placeholder="+49151…" style="margin:0;max-width:170px" autocomplete="off">
          <input name="apikey" placeholder="CallMeBot key" type="password" autocomplete="new-password" style="margin:0;max-width:160px">
          <button class="btn sm">Save and test</button></form>
          <p><a href="/questions">Questions from forms</a> · <a href="/logins">Logins for Pocket</a> · <a href="/applications">Applied by Pocket</a></p></div>"""
        return page("Profile & key", f"""{''.join(top)}
          <div class="card"><h3>Your AI key</h3><p class="muted">Your own Claude or Gemini key writes your CVs and
          letters (you pay your provider directly). It is stored encrypted and never shown again.
          Today: {used} of {user['daily_tailor_limit']} CVs made on request.</p>
          <form method="post" action="/account/cv-limit" style="display:flex;gap:8px;align-items:center;max-width:420px">
          <label class="muted" style="white-space:nowrap">CVs per day when you click</label>
          <input name="limit" type="number" min="1" max="1000" value="{user['daily_tailor_limit']}" style="margin:0;width:90px">
          <button class="btn g sm">Save</button></form>
          <form method="post" action="/account/auto-cvs" style="display:flex;gap:8px;align-items:center;max-width:420px">
          <label class="muted" style="white-space:nowrap">Automatic CVs per day</label>
          <input name="limit" type="number" min="0" max="1000" value="{auto_cvs_of(user)}" style="margin:0;width:90px">
          <button class="btn g sm">Save</button></form>
          <p class="muted">Every open job gets its own CV + letter by itself, newest first, one after
          the other, up to this number a day (0 = off, 1000 = no limit). Jobs with only a short snippet (LinkedIn, alert emails)
          get one too, tailored to the title, company and snippet.</p>
          <p>Saved key: <b>{esc(hint) if hint else 'none yet'}</b></p>
          <form method="post" action="/account/key"><input name="key" type="password" autocomplete="off"
          placeholder="sk-ant-… or AIza…" required><button>Save key</button></form>
          {'<form method="post" action="/account/key/delete"><button class="btn g">Remove my key</button></form>' if hint else ''}</div>
          <div class="card"><h3>Job-alert emails (LinkedIn, StepStone, Indeed, …)</h3><p class="muted">Every
          30 minutes the jobs in the alert emails these sites send you are added to your list. Your Gmail is
          only read, never changed. You need a Gmail <b>app password</b> (Google account → Security →
          2-Step Verification → App passwords), not your normal password. It is stored encrypted.</p>
          {''.join(f'<form method="post" action="/account/mailbox/delete" style="display:flex;gap:10px;align-items:center;margin:0 0 8px">'
                   f'<input type="hidden" name="slot" value="{esc(n)}"><span>📬 Reading <b>{esc(h)}</b></span>'
                   f'<button class="btn g sm">Stop reading this one</button></form>' for n, h in boxes)
           or '<p>Reading: <b>no mailbox yet</b></p>'}
          {'' if len(boxes) >= MAX_MAILBOXES else
           f"""<p class="muted" style="margin-top:12px">{'Add another Gmail (up to ' + str(MAX_MAILBOXES) + '):' if boxes else 'Connect a Gmail:'}</p>
          <form method="post" action="/account/mailbox"><input name="address" type="email" required
          placeholder="you@gmail.com" autocomplete="off"><input name="password" type="password" required
          autocomplete="off" placeholder="16-letter app password"><button>Save and check</button></form>"""}</div>
          {pocket_cards}
          {mydocs.card(files, uid, esc)}
          {mcp_card(uid)}
          <div class="card"><h3>CV photo</h3><p class="muted">Shown small at the top right of every new CV
          (usual in Germany). A clear head-and-shoulders photo, JPG or PNG, at least 300 pixels wide.</p>
          {'<p><img src="/account/photo" alt="Your CV photo" style="width:84px;height:108px;object-fit:cover;border-radius:6px;border:1px solid #333"></p>' if has_photo else '<p>No photo yet: CVs are made without one.</p>'}
          <form method="post" action="/account/photo" enctype="multipart/form-data">
          <input name="photo" type="file" accept="image/jpeg,image/png" required><button>{'Replace photo' if has_photo else 'Upload photo'}</button></form>
          {'<form method="post" action="/account/photo/delete"><button class="btn g">Remove photo</button></form>' if has_photo else ''}</div>
          <div class="card"><h3>Where to search</h3><form method="post" action="/account/region">
          <select name="region">{regions}</select><button>Save</button></form></div>
          <div class="card"><h3>Your profile</h3><p class="muted">Your CV facts (profile.yaml). Your skills and
          titles decide which jobs you see.</p><form method="post" action="/account/profile">
          <textarea name="text" spellcheck="false">{esc(profile_text)}</textarea><button>Save profile</button></form></div>
          <div class="card"><h3>Search settings (optional)</h3><p class="muted">Only what you want different from the
          defaults, e.g.<br><code>search:<br>&nbsp;&nbsp;min_score: 60<br>&nbsp;&nbsp;german_level: B1</code></p>
          <form method="post" action="/account/config"><textarea name="text" spellcheck="false" style="min-height:140px">{esc(config_text)}</textarea>
          <button>Save settings</button></form></div>
          <div class="card"><h3>Search now</h3><p class="muted">Scores the newest jobs for you right away
          (the full search for everybody runs every 30 minutes).</p>
          <form method="post" action="/account/search-now"><button>Search now</button></form></div>
          <div class="card"><h3>Your CV</h3><p class="muted">Your CV as this profile gives it, for no particular job
          (your own order of points, no AI, nothing counted). CVs for a job are tailored to its ad.</p>
          <p><a class="btn g" href="/account/cv">Download my CV (PDF)</a>
          <a class="btn g" href="/account/cv?format=docx">Word</a></p></div>
          <div class="card"><h3>Your data</h3><p><a class="btn g" href="/account/export">Download all my data</a></p>
          <form method="post" action="/logout-everywhere"><button class="btn g">Sign out on all devices</button></form>
          <form method="post" action="/account/delete"><p class="muted">Delete my account: all jobs, documents,
          profile and key are removed for good. Type DELETE to confirm.</p><input name="confirm" autocomplete="off">
          <button class="red">Delete my account</button></form></div>""", user)

    def save_profile_field(uid: str, field: str, value: str) -> None:
        with as_user(engine, uid) as conn:
            exists = conn.execute(select(profiles.c.user_id).where(profiles.c.user_id == uid)).first()
            if exists:
                conn.execute(update(profiles).where(profiles.c.user_id == uid).values(**{field: value, "updated_at": now()}))
            else:
                conn.execute(insert(profiles).values(user_id=uid, **{field: value}, updated_at=now()))

    def rematch(uid: str) -> None:
        """Settings changed: recent jobs not in your list yet are scored with the new profile. Jobs already in it
        keep their status: a skipped job stays skipped (no numbers going up and down); open jobs get the fit check
        again with the new settings (free: the AI's earlier reading is reused)."""
        with engine.begin() as conn:
            last = conn.execute(select(func.max(postings.c.seq))).scalar() or 0
            conn.execute(update(users).where(users.c.id == uid).values(matched_upto=max(0, last - 3000)))
        with as_user(engine, uid) as conn:
            queue.enqueue(conn, "match", {}, uid, priority=2, dedupe_key=f"match:{uid}:changed:{int(now() // 60)}")
            queue.enqueue(conn, "fitcheck", {}, uid, priority=4, dedupe_key=f"fitcheck:{uid}:changed:{int(now() // 60)}")

    @app.post("/account/profile")
    def save_profile(request: Request, text: str = Form("")):
        user = current(request)
        if not user:
            return go_login()
        if len(text) > 200_000:
            return RedirectResponse("/account?err=" + quote("The profile is too long."), status_code=303)
        problem = profile_ok(text)
        if problem:
            return RedirectResponse("/account?err=" + quote(problem), status_code=303)
        save_profile_field(user["id"], "profile_yaml", text)
        rematch(user["id"])
        return RedirectResponse("/account?msg=" + quote("Profile saved. New jobs and new CVs use it; skipped jobs stay skipped."), status_code=303)

    @app.post("/account/config")
    def save_config(request: Request, text: str = Form("")):
        import yaml
        user = current(request)
        if not user:
            return go_login()
        try:
            data = yaml.safe_load(text or "") or {}
            if not isinstance(data, dict):
                raise ValueError("use name: value lines")
        except (yaml.YAMLError, ValueError) as exc:
            return RedirectResponse("/account?err=" + quote(f"Settings not saved: {exc}"[:300]), status_code=303)
        if "sources" in data and user["role"] != "admin":         # which sites are searched is the company's call
            data.pop("sources")
            text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        save_profile_field(user["id"], "config_yaml", text[:50_000])
        rematch(user["id"])
        return RedirectResponse("/account?msg=" + quote("Settings saved."), status_code=303)

    @app.post("/account/key")
    def save_key(request: Request, key: str = Form(...)):
        user = current(request)
        if not user:
            return go_login()
        key = re.sub(r"\s", "", key)
        if not (20 <= len(key) <= 300) or not re.fullmatch(r"[A-Za-z0-9_\-.:]+", key):
            return RedirectResponse("/account?err=" + quote("That does not look like an API key."), status_code=303)
        with as_user(engine, user["id"]) as conn:
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == "ai_key")))
            conn.execute(insert(secrets_table).values(user_id=user["id"], name="ai_key", value=box.seal(key),
                                                      hint=key_hint(key), updated_at=now()))
        log_event(user["id"], "AI key saved", request, key_hint(key))
        return RedirectResponse("/account?msg=" + quote("Key saved (encrypted)."), status_code=303)

    @app.post("/account/key/delete")
    def delete_key(request: Request):
        user = current(request)
        if not user:
            return go_login()
        with as_user(engine, user["id"]) as conn:
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == "ai_key")))
        log_event(user["id"], "AI key removed", request)
        return RedirectResponse("/account?msg=" + quote("Key removed."), status_code=303)

    def check_mailbox(address: str, password: str) -> str:
        """Log in once (read-only, nothing fetched) so a wrong password shows now, not silently later."""
        import imaplib
        try:
            with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as imap:
                imap.login(address, password)
        except imaplib.IMAP4.error:
            return "Gmail did not accept this. Use an app password (not your normal password) and check IMAP is on."
        except OSError:
            return "Gmail could not be reached right now. Please try again in a minute."
        return ""

    def coverage_report() -> str:
        """Jobs per source (found in the last 24 h / 7 days, posted in the last 24 h), careers sites read,
        feeds and their errors, duplicates merged. Counts only, no user data."""
        import json as _json
        p = postings.c
        day, week = now() - 86400, now() - 7 * 86400
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with engine.connect() as conn:
            rows = conn.execute(select(
                p.source, func.count(),
                func.sum(case((p.collected_at >= day, 1), else_=0)),
                func.sum(case((p.collected_at >= week, 1), else_=0)),
                func.sum(case((p.posted_at >= yesterday, 1), else_=0)),
                func.sum(case((p.closed.is_(False), 1), else_=0)),
                func.sum(case((p.sources.like("%,%"), 1), else_=0)))
                .group_by(p.source).order_by(func.count().desc())).all()
            raw = conn.execute(select(service_settings.c.value, service_settings.c.updated_at)
                               .where(service_settings.c.name == "coverage")).first()
        cov = {}
        if raw:
            try:
                cov = _json.loads(raw[0])
            except ValueError:
                cov = {}
        trs = "".join(f"<tr><td>{esc(source_name(s or '?'))}</td><td>{d or 0}</td><td>{w or 0}</td><td>{f or 0}</td>"
                      f"<td>{o or 0}</td><td>{n}</td><td>{m or 0}</td></tr>" for s, n, d, w, f, o, m in rows)
        boards = cov.get("boards") or {}
        brows = "".join(
            f"<tr><td>{esc(k)}</td><td>{b.get('read', 0)}</td><td>{b.get('failed', 0)}</td><td>{b.get('jobs', 0)}</td>"
            f"<td class='muted'>{esc(', '.join(f'{a}: {n}' for a, n in sorted((b.get('by_ats') or {}).items())))}</td></tr>"
            for k, b in boards.items())
        berrs = [e for b in boards.values() for e in b.get("errors") or []]
        frows = "".join(
            f"<tr><td>{esc(source_name(k))}</td><td>{time.strftime('%d %b %H:%M', time.localtime(v.get('at') or 0))}</td>"
            f"<td>{v.get('jobs', 0)}</td><td class='muted'>{esc(v.get('error') or 'ok')}</td></tr>"
            for k, v in sorted((cov.get("feeds") or {}).items()))
        return (f'<div class="card"><h3>Sources</h3><p class="muted">Jobs per source: found in the last 24 hours / 7 days, '
                f'posted since yesterday, still open, all time, and found on more than one site (kept once).'
                f'{" Last search merged " + str(cov.get("merged", 0)) + " duplicates." if cov else ""}</p>'
                f'<table><tr><th>Source</th><th>24 h</th><th>7 days</th><th>Posted &lt;24 h</th><th>Open</th>'
                f'<th>All</th><th>On several sites</th></tr>{trs}</table>'
                f'<h3 style="margin-top:18px">Company careers sites read in the last search</h3>'
                f'<table><tr><th>Country</th><th>Read</th><th>Failed</th><th>Jobs</th><th>By system</th></tr>'
                f'{brows or "<tr><td colspan=5>after the next search</td></tr>"}</table>'
                + (f'<p class="muted">Errors: {esc("; ".join(berrs[:8]))}</p>' if berrs else "")
                + f'<h3 style="margin-top:18px">Job feeds</h3><table><tr><th>Feed</th><th>Last read</th><th>Jobs</th>'
                  f'<th>Status</th></tr>{frows or "<tr><td colspan=4>after the next search</td></tr>"}</table></div>')

    @app.get("/stats", response_class=HTMLResponse)
    def stats_page(request: Request):
        from .stats import page_body
        user = current(request)
        if not user:
            return go_login()
        return page("Stats", page_body(engine, user["id"], as_user, source_name, admin=user["role"] == "admin"), user)

    @app.get("/applications", response_class=HTMLResponse)
    def applications_page(request: Request):
        from . import autoapply
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        rows = autoapply.recent(engine, as_user, user["id"])
        from . import formanswers
        waiting = len(formanswers.pending(files, user["id"]))
        names = {"applied": ("✅ Applied", "ok"), "unconfirmed": ("📨 Sent, no confirmation", "warn"),
                 "blocked": ("✋ Needs you", "warn"), "skipped": ("⏭ Skipped (fit check)", ""),
                 "error": ("⚠ Did not work", "warn"), "test": ("🧪 Test: ready to send", ""),
                 "working": ("⏳ Applying now", "")}
        today = time.mktime(date.today().timetuple())
        count = {}
        for r in rows:
            if r.at >= today:
                count[r.outcome] = count.get(r.outcome, 0) + 1
        head = (f'<div class="card"><h2>Applied by Pocket</h2><p class="muted">Pocket applies by itself at 8, 13 and 18 '
                f'o\'clock to open jobs that pass the fit check, with the tailored CV and letter. It stops and lists the job '
                f'here when a site needs you: a CAPTCHA, a sign-in, a question it cannot answer from your facts, or a '
                f'consent box other than "process my data for this application". '
                f'{"It is <b>on</b>." if user.get("autoapply") else "It is <b>off</b>: switch it on on the Profile page."}'
                f'</p><p>Today: <b>{count.get("applied", 0)}</b> applied · {count.get("unconfirmed", 0)} sent without '
                f'confirmation · {count.get("blocked", 0)} need you · {count.get("skipped", 0)} skipped</p>'
                f'<p><a href="/questions">Questions from forms</a>{" (" + str(waiting) + " waiting)" if waiting else ""} · '
                f'<a href="/logins">Logins for Pocket</a></p>'
                f'<form method="post" action="/applications/test"><button class="btn g sm">Test run: fill up to 10 '
                f'forms but do not send them</button></form></div>')
        for k, (label, cls) in list(names.items()):
            names.setdefault(f"test-{k}"[:16], ("🧪 Test: " + label.split(" ", 1)[1], ""))
        body = "".join(
            f'<tr><td class="muted">{time.strftime("%d %b %H:%M", time.localtime(r.at))}</td>'
            f'<td>{esc((r.title or "") + " – " + (r.company or ""))}</td>'
            f'<td><span class="chip {names.get(r.outcome, (r.outcome, ""))[1]}">{names.get(r.outcome, (r.outcome, ""))[0]}</span></td>'
            f'<td class="muted">{esc(r.detail or "")}</td>'
            f'<td>{f"<a href={chr(34)}{esc(r.url)}{chr(34)} target=_blank rel=noopener>open</a>" if r.url else ""}'
            f'{f" · <a href={chr(34)}/applications/proof/{r.id}{chr(34)} target=_blank>proof</a>" if r.shot_key else ""}</td></tr>'
            for r in rows)
        table = (f'<div class="card"><table><tr><th>When</th><th>Job</th><th>Result</th><th>Details</th><th></th></tr>'
                 f'{body}</table></div>' if rows else '<div class="card"><p>No applications yet.</p></div>')
        return page("Applied by Pocket", head + table, user)

    @app.get("/questions", response_class=HTMLResponse)
    def questions_page(request: Request, msg: str = ""):
        from . import formanswers
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        uid = user["id"]
        try:
            formanswers.backfill_from_log(engine, files, uid)       # questions from earlier runs' reports
        except Exception:
            pass

        def row(e, waiting):
            opts = e.get("options") or []
            field = (f'<select name="answer" style="margin:0;max-width:320px"><option value=""></option>' +
                     "".join(f'<option {"selected" if o == e.get("answer") else ""}>{esc(o)}</option>' for o in opts) +
                     '</select>') if opts else \
                    f'<input name="answer" value="{esc(e.get("answer") or "")}" style="margin:0;max-width:420px" autocomplete="off">'
            asked = f'<div class="muted" style="font-size:12px">Asked by {esc(", ".join(e.get("jobs") or []))}</div>' if e.get("jobs") else ""
            return (f'<form method="post" action="/questions" style="border-top:1px solid #2a2a2e;padding:10px 0">'
                    f'<div><b>{esc(e["question"])}</b></div>{asked}'
                    f'<input type="hidden" name="question" value="{esc(e["question"])}">'
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:6px">{field}'
                    f'<button class="btn sm">{"Save answer" if waiting else "Update"}</button>'
                    f'<button class="btn g sm" name="forget" value="1">Remove</button></div></form>')
        wait, done = formanswers.pending(files, uid), formanswers.answered(files, uid)
        body = (f'<div class="card"><h2>Questions from application forms</h2><p class="muted">When a form asks something '
                f'that is not in your profile, Pocket saves the question here and leaves the job for later. Answer it once '
                f'(here, or tell Pocket in the chat): Pocket and Muse use the answer for every form, and the jobs that '
                f'waited are tried again in the next run. Only write true answers.</p>'
                + (f'<p class="ok">{esc(msg)}</p>' if msg else "") + '</div>'
                f'<div class="card"><h3>Waiting for you ({len(wait)})</h3>'
                + ("".join(row(e, True) for e in wait) or "<p>Nothing waiting.</p>") + '</div>'
                f'<div class="card"><h3>Your saved answers ({len(done)})</h3>'
                + ("".join(row(e, False) for e in done) or "<p>None yet.</p>") +
                '<form method="post" action="/questions" style="border-top:1px solid #2a2a2e;padding:10px 0">'
                '<div><b>Add an answer before a form asks</b></div><div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">'
                '<input name="question" placeholder="Question, e.g. Notice period" style="margin:0;max-width:300px" required>'
                '<input name="answer" placeholder="Your answer" style="margin:0;max-width:300px" required>'
                '<button class="btn sm">Add</button></div></form></div>')
        return page("Questions", body, user)

    @app.post("/questions")
    def save_question(request: Request, question: str = Form(""), answer: str = Form(""), forget: str = Form("")):
        from . import formanswers
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        if not question.strip():
            return RedirectResponse("/questions", status_code=303)
        msg = (formanswers.forget(files, user["id"], question) if forget else
               formanswers.answer(files, user["id"], question, answer))
        return RedirectResponse("/questions?msg=" + quote(msg[:200]), status_code=303)

    @app.get("/applications/proof/{entry}")
    def application_proof(request: Request, entry: int):
        from .schema import apply_log
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        with as_user(engine, user["id"]) as conn:
            key = conn.execute(select(apply_log.c.shot_key).where(and_(apply_log.c.user_id == user["id"],
                                                                       apply_log.c.id == entry))).scalar()
        if not key or not key.startswith(f"users/{user['id']}/") or not files.exists(key):
            return PlainTextResponse("not found", status_code=404)
        return Response(files.get(key), media_type="image/png")

    @app.get("/logins", response_class=HTMLResponse)
    def logins_page(request: Request):
        from . import sitelogins
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        with as_user(engine, user["id"]) as conn:
            have = sitelogins.saved(conn, box, user["id"])
            need = sitelogins.needed(conn, user["id"], {h["site"] for h in have})

        def form(site: str = "") -> str:
            where = (f'<input type="hidden" name="site" value="{esc(site)}"><b>{esc(site)}</b>' if site else
                     '<input name="site" placeholder="site, e.g. linkedin.com" required style="margin:0;max-width:220px">')
            return (f'<form method="post" action="/logins" autocomplete="off" style="display:flex;gap:8px;flex-wrap:wrap;'
                    f'align-items:center">{where}<input name="username" placeholder="email or username" required '
                    f'autocomplete="off" style="margin:0;max-width:240px"><input name="password" type="password" '
                    f'placeholder="password" required autocomplete="new-password" style="margin:0;max-width:200px">'
                    f'<button class="btn sm">Save</button></form>')
        need_html = "".join(f'<div style="margin:10px 0">{form(n["site"])}<span class="muted">stopped {n["jobs"]} '
                            f'application(s)</span></div>' for n in need)
        have_html = "".join(f'<tr><td>{esc(h["site"])}</td><td class="muted">{esc(h["username"])}</td><td>'
                            f'<form method="post" action="/logins/delete" style="margin:0"><input type="hidden" '
                            f'name="site" value="{esc(h["site"])}"><button class="btn g sm">Remove</button></form>'
                            f'</td></tr>' for h in have)
        body = (f'<div class="card"><h2>Logins for Pocket</h2><p class="muted">When a careers site or LinkedIn asks Pocket '
                f'to sign in, it asks you here once. Your password is stored encrypted, never shown again, and only '
                f'used by Pocket to sign in on that site. Pocket remembers the session, so it rarely signs in again. A '
                f'verification code or CAPTCHA still comes to you: then sign in once yourself on that site.</p></div>'
                + (f'<div class="card"><h3>Pocket needs these</h3>{need_html}</div>' if need else "")
                + f'<div class="card"><h3>Saved</h3>'
                + (f'<table><tr><th>Site</th><th>Login</th><th></th></tr>{have_html}</table>' if have else '<p>None yet.</p>')
                + f'<h3>Add a login</h3>{form()}</div>')
        return page("Logins for Pocket", body, user)

    @app.post("/logins")
    def save_login(request: Request, site: str = Form(...), username: str = Form(...), password: str = Form(...)):
        from . import sitelogins
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        try:
            sitelogins.save(engine, box, user["id"], site, username, password)
        except ValueError as exc:
            return RedirectResponse("/logins?err=" + quote(str(exc)), status_code=303)
        log_event(user["id"], f"login saved for {sitelogins.site_of(site)}", request)
        return RedirectResponse("/logins?msg=" + quote(f"Saved. Pocket signs in on {sitelogins.site_of(site)} by itself "
                                                       f"from the next run."), status_code=303)

    @app.post("/logins/delete")
    def delete_login(request: Request, site: str = Form(...)):
        from . import sitelogins
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        sitelogins.remove(engine, user["id"], site)
        log_event(user["id"], f"login removed for {sitelogins.site_of(site)}", request)
        return RedirectResponse("/logins?msg=" + quote("Removed."), status_code=303)

    @app.post("/account/whatsapp")
    def save_whatsapp(request: Request, phone: str = Form(""), apikey: str = Form("")):
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        phone = re.sub(r"[^\d+]", "", phone)
        if not (phone.startswith("+") and len(phone) >= 9 and apikey.strip().isdigit()):
            return RedirectResponse("/account?err=" + quote("Phone like +49151… and the number CallMeBot sent you."),
                                    status_code=303)
        with as_user(engine, user["id"]) as conn:
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == "callmebot")))
            conn.execute(insert(secrets_table).values(user_id=user["id"], name="callmebot", updated_at=now(),
                                                      value=box.seal(json.dumps({"phone": phone, "apikey": apikey.strip()})),
                                                      hint=phone[:4] + "…" + phone[-2:]))
        from .autoapply import whatsapp
        ok = whatsapp(engine, box, user["id"], "Pocket: WhatsApp reports are set up. You'll get a short report after "
                                               "every application run.")
        return RedirectResponse("/account?" + ("msg=" + quote("Saved. A test message is on its way to your WhatsApp.")
                                               if ok else "err=" + quote("Saved, but the test message failed: check "
                                                                         "the number and the CallMeBot key.")),
                                status_code=303)

    @app.post("/account/telegram")
    def save_telegram(request: Request, token: str = Form("")):
        """Step 1: the bot token from @BotFather (kept sealed). Step 2: /account/telegram/find."""
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        token = token.strip()
        if not re.fullmatch(r"\d{6,12}:[\w-]{30,50}", token):
            return RedirectResponse("/account?err=" + quote("That doesn't look like a bot token from @BotFather "
                                                            "(numbers, a colon, then letters)."), status_code=303)
        with as_user(engine, user["id"]) as conn:
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == "telegram")))
            conn.execute(insert(secrets_table).values(user_id=user["id"], name="telegram", updated_at=now(),
                                                      value=box.seal(json.dumps({"token": token, "chat": ""})),
                                                      hint="waiting for your hi"))
        return RedirectResponse("/account?msg=" + quote("Bot saved. Now send your bot \"hi\" in Telegram, then "
                                                        "click 'Find my chat'."), status_code=303)

    @app.post("/account/telegram/find")
    def find_telegram(request: Request):
        from .autoapply import telegram, telegram_find_chat
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        with as_user(engine, user["id"]) as conn:
            sealed = conn.execute(select(secrets_table.c.value).where(and_(
                secrets_table.c.user_id == user["id"], secrets_table.c.name == "telegram"))).scalar()
        if not sealed:
            return RedirectResponse("/account?err=" + quote("Save the bot token first."), status_code=303)
        cfg = json.loads(box.open(sealed))
        try:
            chat = telegram_find_chat(cfg["token"])
        except Exception:
            chat = ""
        if not chat:
            return RedirectResponse("/account?err=" + quote("No message found yet: send your bot \"hi\" in Telegram, "
                                                            "wait a few seconds, then try again."), status_code=303)
        with as_user(engine, user["id"]) as conn:
            conn.execute(update(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == "telegram"))
                         .values(value=box.seal(json.dumps({**cfg, "chat": chat})), hint="connected", updated_at=now()))
        ok = telegram(engine, box, user["id"], "Pocket: Telegram reports are set up. You'll get a short report after "
                                               "every application run.")
        return RedirectResponse("/account?" + ("msg=" + quote("Connected. A test message is in your Telegram.") if ok
                                               else "err=" + quote("Chat found, but the test message failed.")),
                                status_code=303)

    @app.post("/applications/test")
    def applications_test(request: Request):
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        with as_user(engine, user["id"]) as conn:
            queue.enqueue(conn, "autoapply", {"test": True}, user["id"], priority=3,
                          dedupe_key=f"autoapply-test:{user['id']}:{int(now() // 600)}")
        return RedirectResponse("/applications?msg=" + quote("Test run started: results appear here in a few minutes."),
                                status_code=303)

    @app.post("/account/autoapply")
    def save_autoapply(request: Request, on: str = Form("")):
        user = current(request)
        if not user:
            return go_login()
        if not pocket_user(user):
            return RedirectResponse("/", status_code=303)
        enabled = on == "1"
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == user["id"]).values(autoapply=enabled))
        log_event(user["id"], f"automatic applying {'on' if enabled else 'off'}", request)
        return RedirectResponse("/account?msg=" + quote(
            "Pocket now applies by itself at 8, 13 and 18 o'clock." if enabled else "Pocket no longer applies by itself."),
            status_code=303)

    @app.get("/account/cv")
    def my_general_cv(request: Request, format: str = "pdf"):
        """The CV as the saved profile gives it, for no particular job (no AI call): to check and to keep."""
        user = current(request)
        if not user:
            return go_login()
        with as_user(engine, user["id"]) as conn:
            prof = conn.execute(select(profiles.c.profile_yaml, profiles.c.config_yaml)
                                .where(profiles.c.user_id == user["id"])).first()
        if not prof or not (prof[0] or "").strip():
            return RedirectResponse("/account?err=" + quote("Save your profile first, then the CV can be made."),
                                    status_code=303)
        from .tailoring import general_cv
        try:
            data, name = general_cv(files, user["id"], prof[0], prof[1] or "", "docx" if format == "docx" else "pdf")
        except Exception:
            log.exception("could not make the general CV")
            return RedirectResponse("/account?err=" + quote("The CV could not be made from this profile. Check the "
                                                            "profile text for a mistake."), status_code=303)
        kind = ("application/pdf" if name.endswith(".pdf")
                else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return Response(data, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                                        "Cache-Control": "private, no-store"})

    @app.get("/account/photo")
    def show_photo(request: Request):
        user = current(request)
        if not user or not files.exists(photo_key(user["id"])):
            return PlainTextResponse("no photo", status_code=404)
        return Response(files.get(photo_key(user["id"])), media_type="image/jpeg",
                        headers={"Cache-Control": "private, no-store"})

    @app.post("/account/photo")
    async def save_photo(request: Request, photo: UploadFile = File(...)):
        user = current(request)
        if not user:
            return go_login()
        data = await photo.read(MAX_PHOTO_BYTES + 1)
        try:
            clean = clean_photo(data)
        except ValueError as exc:
            return RedirectResponse("/account?err=" + quote(str(exc)), status_code=303)
        files.put(photo_key(user["id"]), clean)
        log_event(user["id"], "photo saved", request)
        return RedirectResponse("/account?msg=" + quote("Photo saved. New CVs show it; use ↻ Remake for older ones."),
                                status_code=303)

    @app.post("/account/documents")
    async def upload_document(request: Request, doc: UploadFile = File(...), kind: str = Form("other"),
                              label: str = Form("")):
        user = current(request)
        if not user:
            return go_login()
        data = await doc.read(mydocs.MAX_BYTES + 1)
        try:
            saved = mydocs.add_doc(files, user["id"], kind, label, doc.filename or "", data)
        except ValueError as exc:
            return RedirectResponse("/account?err=" + quote(str(exc)), status_code=303)
        log_event(user["id"], f"document saved ({saved['kind']})", request)
        return RedirectResponse("/account?msg=" + quote(f"Saved: {saved['name']}."), status_code=303)

    @app.get("/account/documents/{doc_id}")
    def download_document(request: Request, doc_id: str):
        user = current(request)
        if not user:
            return go_login()
        d = mydocs.find_doc(files, user["id"], doc_id)
        if not d:
            return PlainTextResponse("not found", status_code=404)
        return Response(files.get(d["key"]), media_type=mydocs.media_type(d),
                        headers={"Content-Disposition": f'inline; filename="{quote(d["file"])}"'})

    @app.post("/account/documents/{doc_id}/delete")
    def remove_document(request: Request, doc_id: str):
        user = current(request)
        if not user:
            return go_login()
        if mydocs.delete_doc(files, user["id"], doc_id):
            log_event(user["id"], "document removed", request)
        return RedirectResponse("/account?msg=" + quote("Document removed."), status_code=303)

    @app.post("/account/photo/delete")
    def delete_photo(request: Request):
        user = current(request)
        if not user:
            return go_login()
        files.delete_prefix(f"users/{user['id']}/photo/")
        log_event(user["id"], "photo removed", request)
        return RedirectResponse("/account?msg=" + quote("Photo removed."), status_code=303)

    @app.post("/account/mailbox")
    def save_mailbox(request: Request, address: str = Form(...), password: str = Form(...)):
        import json
        user = current(request)
        if not user:
            return go_login()
        address, password = address.strip().lower(), re.sub(r"\s", "", password)
        if not EMAIL.match(address) or not (8 <= len(password) <= 64):
            return RedirectResponse("/account?err=" + quote("Please enter your Gmail address and app password."),
                                    status_code=303)
        problem = check_mailbox(address, password)
        if problem:
            return RedirectResponse("/account?err=" + quote(problem), status_code=303)
        with as_user(engine, user["id"]) as conn:
            have = {}
            for n, sealed in conn.execute(select(secrets_table.c.name, secrets_table.c.value).where(and_(
                    secrets_table.c.user_id == user["id"], secrets_table.c.name.like("mailbox%")))):
                try:
                    have[json.loads(box.open(sealed))["address"]] = n
                except Exception:
                    have[f"?{n}"] = n
            slot = have.get(address) or next((n for n in MAILBOX_SLOTS if n not in have.values()), None)
            if not slot:
                return RedirectResponse("/account?err=" + quote(f"You can connect up to {MAX_MAILBOXES} mailboxes. "
                                                                "Stop reading one first."), status_code=303)
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == slot)))
            conn.execute(insert(secrets_table).values(
                user_id=user["id"], name=slot, hint=address[:32], updated_at=now(),
                value=box.seal(json.dumps({"address": address, "password": password}))))
        log_event(user["id"], "mailbox saved", request, address)
        return RedirectResponse("/account?msg=" + quote("Gmail connected: job-alert emails are read from the next "
                                                        "search on (every 30 minutes)."), status_code=303)

    @app.post("/account/mailbox/delete")
    def delete_mailbox(request: Request, slot: str = Form("mailbox")):
        user = current(request)
        if not user:
            return go_login()
        if slot not in MAILBOX_SLOTS:
            return PlainTextResponse("unknown mailbox", status_code=400)
        with as_user(engine, user["id"]) as conn:
            conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user["id"],
                                                          secrets_table.c.name == slot)))
        log_event(user["id"], "mailbox removed", request, slot)
        return RedirectResponse("/account?msg=" + quote("That mailbox is no longer read."), status_code=303)

    @app.post("/account/cv-limit")
    def save_cv_limit(request: Request, limit: int = Form(...)):
        """How many CVs + letters your clicks may make per day (each costs a few cents on your own AI key)."""
        user = current(request)
        if not user:
            return go_login()
        limit = max(1, min(NO_LIMIT, int(limit)))
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == user["id"]).values(daily_tailor_limit=limit))
        with as_user(engine, user["id"]) as conn:       # anything waiting because of the old limit can go now
            conn.execute(update(tasks).where(and_(tasks.c.user_id == user["id"], tasks.c.kind == "tailor",
                                                  tasks.c.status == "queued")).values(run_after=now()))
        return RedirectResponse("/account?msg=" + quote(
            "Saved: no daily limit." if limit >= NO_LIMIT else f"Saved: up to {limit} CVs per day."), status_code=303)

    NO_LIMIT = 1000                                  # "no limit" (each person decides for their own key)

    def auto_cvs_of(user) -> int:
        from .tailoring import AUTO_DEFAULT
        n = user.get("auto_cvs") if hasattr(user, "get") else None
        return AUTO_DEFAULT if n is None else int(n)

    @app.post("/account/auto-cvs")
    def save_auto_cvs(request: Request, limit: int = Form(...)):
        """How many CVs + letters are made by themselves per day for open jobs (on your own AI key)."""
        user = current(request)
        if not user:
            return go_login()
        limit = max(0, min(NO_LIMIT, int(limit)))
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == user["id"]).values(auto_cvs=limit))
        if limit:                                   # the worker (owner login) picks the jobs and queues the CVs now
            with as_user(engine, user["id"]) as conn:
                queue.enqueue(conn, "match", {}, user["id"], priority=3,
                              dedupe_key=f"match:{user['id']}:autocv:{int(now() // 60)}")
        return RedirectResponse("/account?msg=" + quote(
            ("Saved: a CV for every open job, no daily limit." if limit >= NO_LIMIT else
             f"Saved: up to {limit} automatic CVs per day.") if limit else "Automatic CVs are off."), status_code=303)

    @app.post("/account/region")
    def save_region(request: Request, region: str = Form(...)):
        user = current(request)
        if not user:
            return go_login()
        if region in ("germany", "india", "germany,india") and region != user["region"]:
            with engine.begin() as conn:
                conn.execute(update(users).where(users.c.id == user["id"]).values(region=region))
            rematch(user["id"])
        return RedirectResponse("/account?msg=" + quote("Saved."), status_code=303)

    @app.post("/account/search-now")
    def search_now(request: Request):
        user = current(request)
        if not user:
            return go_login()
        with as_user(engine, user["id"]) as conn:
            queued = queue.enqueue(conn, "match", {}, user["id"], priority=2,
                                   dedupe_key=f"match:{user['id']}:now:{int(now() // 300)}")
        msg = "Searching now: new jobs appear on My jobs in a minute." if queued else "Already searching for you."
        return RedirectResponse("/account?msg=" + quote(msg), status_code=303)

    @app.get("/account/export")
    def export(request: Request):
        """Everything stored about the user (GDPR art. 15/20), as one JSON file. The key stays secret."""
        user = current(request)
        if not user:
            return go_login()
        uid = user["id"]
        with as_user(engine, uid) as conn:
            mine = [dict(r) for r in conn.execute(
                select(matches, postings.c.company, postings.c.title, postings.c.url)
                .join(postings, postings.c.uid == matches.c.posting_uid).where(matches.c.user_id == uid)).mappings()]
            prof = conn.execute(select(profiles).where(profiles.c.user_id == uid)).mappings().first()
            used = [dict(r) for r in conn.execute(select(usage).where(usage.c.user_id == uid)).mappings()]
        account_data = {k: v for k, v in user.items() if k not in ("password_hash", "session_version")}
        data = {"account": account_data, "profile": dict(prof) if prof else {}, "jobs": mine, "ai_usage": used,
                "exported_at": time.strftime("%Y-%m-%d %H:%M")}
        log_event(uid, "data exported", request)
        return Response(json.dumps(data, indent=1, default=str), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="my-job-hunter-data.json"'})

    @app.post("/account/delete")
    def delete_account(request: Request, confirm: str = Form("")):
        """Right to erasure: rows go (ON DELETE CASCADE), files go, the audit keeps only 'account deleted'."""
        user = current(request)
        if not user:
            return go_login()
        if confirm.strip() != "DELETE":
            return RedirectResponse("/account?err=" + quote("Type DELETE to delete your account."), status_code=303)
        uid = user["id"]
        files.delete_prefix(f"users/{uid}/")
        with as_user(engine, uid) as conn:
            for table in (matches, profiles, secrets_table, usage, tasks):
                conn.execute(delete(table).where(table.c.user_id == uid))
        with engine.begin() as conn:
            conn.execute(delete(users).where(users.c.id == uid))
        log_event(uid, "account deleted", request)
        resp = go_login("Your account and all its data are deleted.")
        resp.delete_cookie(COOKIE)
        return resp

    # ------------------------------------------------------------------ admin (no access to users' data)
    @app.get("/jako")
    def open_jako(request: Request):
        """Hand the owner over to Pocket (own server address) with a 2-minute signed ticket."""
        user = current(request)
        jako = os.environ.get("JAKO_PUBLIC_URL", "").rstrip("/")
        if not user:
            return go_login()
        if user["role"] != "admin" or not jako:
            return PlainTextResponse("not found", status_code=404)
        log_event(user["id"], "opened Pocket", request)
        return RedirectResponse(f"{jako}/login?t={quote(sign({'u': user['id']}, 'jako-ticket', 120))}", status_code=303)

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, msg: str = "", err: str = ""):
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not found", status_code=404)
        with engine.connect() as conn:
            people = conn.execute(select(users.c.id, users.c.email, users.c.email_verified, users.c.disabled,
                                         users.c.role, users.c.last_login, users.c.created_at)
                                  .order_by(users.c.created_at.desc()).limit(500)).mappings().all()
            n_postings = conn.execute(select(func.count()).select_from(postings)).scalar()
            inv = conn.execute(select(invites).order_by(invites.c.created_at.desc()).limit(50)).mappings().all()
        q = queue.counts(engine)
        def ago(ts) -> str:
            if not ts:
                return "–"
            m = int((now() - ts) // 60)
            return f"{m} min ago" if m < 120 else f"{m // 60} h ago"
        def took(r) -> str:
            if r["status"] == "running":
                return f"running for {int((now() - (r['locked_at'] or now())) // 60)} min"
            if r["locked_at"] and r["finished_at"]:
                return f"{max(1, int((r['finished_at'] - r['locked_at']) // 60))} min"
            return "–"
        with engine.connect() as conn:
            if conn.dialect.name == "postgresql":
                orphans = conn.execute(text("SELECT status, n, first, last, reason FROM orphan_matches")).all()
            else:
                orphans = conn.execute(text(
                    "SELECT m.status, count(*), min(m.matched_at), max(m.matched_at), min(m.excluded_reason) FROM matches m "
                    "LEFT JOIN postings p ON p.uid = m.posting_uid WHERE p.uid IS NULL GROUP BY m.status")).all()
        stamp = lambda ts: time.strftime("%d %b %H:%M", time.localtime(ts)) if ts else "–"   # noqa: E731
        orows = "".join(f"<tr><td>{esc(s)}</td><td>{n}</td><td>{stamp(a)}</td><td>{stamp(b)}</td><td class='muted'>{esc((r or '')[:60])}</td></tr>"
                        for s, n, a, b, r in orphans)
        orphan_html = (f"<h3 style='margin-top:18px'>List entries without a job ad</h3><table><tr><th>Status</th><th>n</th>"
                       f"<th>first</th><th>last</th><th>e.g. reason</th></tr>{orows}</table>") if orows else ""
        coverage_html = coverage_report()
        with engine.connect() as conn:
            misses = json.loads(conn.execute(select(service_settings.c.value)
                                             .where(service_settings.c.name == "mcp_misses")).scalar() or "[]")
        with engine.connect() as conn:
            retrying = conn.execute(select(tasks.c.kind, tasks.c.attempts, tasks.c.run_after, tasks.c.error)
                                    .where(and_(tasks.c.status == "queued", tasks.c.attempts > 0,
                                                func.coalesce(tasks.c.error, "") != ""))
                                    .order_by(tasks.c.id.desc()).limit(10)).all()
        last_fail = queue.failures(engine)                   # per kind: newest error, when, and how many in 24 h
        from . import notes as notes_
        try:
            with as_user(engine, user["id"]) as conn:        # the admin's own notes only
                my_notes, open_ids = notes_.recent(conn, user["id"]), {n["id"] for n in notes_.open_notes(conn, user["id"])}
        except Exception:
            log.exception("could not read the notes for the admin page")
            my_notes, open_ids = [], set()
        nrows = "".join(
            f"<tr><td>{esc(n['text'])}</td><td class='muted'>"
            + (f"<form method='post' action='/admin/notes/{n['id']}/dismiss'><button class='btn g sm'>Dismiss</button></form>"
               if n["id"] in open_ids else
               f"you answered: {esc(n['answer'])}" if n["answered_at"] else
               "dismissed" if n["dismissed_at"] else "no answer (older than 7 days)")
            + "</td></tr>" for n in my_notes)
        notes_card = (f"<div class='card'><h3>Notes for you</h3><p class='muted'>Left by the daily health check or "
                      f"the maintainer. Your assistant (Muse) tells you an open note the next time it uses Job Hunter "
                      f"and saves your answer.</p><table><tr><th>Note</th><th></th></tr>{nrows}</table></div>"
                      if my_notes else "")
        note_form = ('<form method="post" action="/admin/notes" style="margin:8px 0">'
                     '<input name="text" maxlength="500" placeholder="Leave a note for yourself (your assistant '
                     'reads it out)" style="width:60%"> <button class="btn g sm">Leave note</button></form>')
        with engine.connect() as conn:
            alive = [json.loads(v) for (v,) in conn.execute(select(service_settings.c.value)
                                                             .where(service_settings.c.name.like("alive:%")))]
            alive = [x for x in alive if now() - x["at"] < 86400]   # a worker from an older version: not shown
        workers_html = ('<div class="card"><h3>Background workers</h3><p class="muted">Each worker says it is alive '
                        'once a minute. Older than 3 minutes: it has stopped (shown for a day).</p><table><tr><th>Tasks</th><th>Worker</th>'
                        '<th>Last seen</th><th>Doing</th></tr>' + "".join(
            f"<tr><td>{esc(x['lane'])}</td><td class='muted'>{esc(x['worker'])}</td>"
            f"<td>{'❌ ' if now() - x['at'] > 180 else '✅ '}{ago(x['at'])}</td><td>{esc(x.get('busy') or '–')}</td></tr>"
            for x in sorted(alive, key=lambda x: x["lane"])) + "</table></div>") if alive else ""
        retry_html = ("" if not retrying else
            '<div class="card"><h3>Tasks trying again</h3><table><tr><th>Task</th><th>Tries</th><th>Next try</th>'
            '<th>Last error</th></tr>' + "".join(
                f"<tr><td>{esc(r.kind)}</td><td>{r.attempts}</td><td>{'now' if r.run_after <= now() else 'in ' + str(int((r.run_after - now()) // 60) + 1) + ' min'}</td>"
                f"<td class='muted'>{esc((r.error or '')[:200])}</td></tr>" for r in retrying) + "</table></div>")
        miss_html = ("" if not misses else
            '<div class="card"><h3>Refused connector calls (last 10)</h3><p class="muted">The secret is never stored: '
            'only its length (a correct one has 43 letters), whether its first 6 letters match an address on Profile, '
            'and how it was sent.</p><table><tr><th>When</th><th>Name</th><th>Length</th><th>Start known</th>'
            '<th>Letters ok</th><th>Header / ?key / slash</th><th>Sent by</th></tr>'
            + "".join(f"<tr><td>{ago(m['at'])}</td><td>{esc(m['host'])}</td><td>{m['len']} (raw {m['raw_len']})</td>"
                      f"<td>{'yes' if m['known_start'] else 'no'}</td><td>{'yes' if m['chars_ok'] else 'no'}</td>"
                      f"<td>{'yes' if m['bearer'] else '–'} / {'yes' if m['query'] else '–'} / "
                      f"{'yes' if m['slash'] else '–'}</td><td class='muted'>{esc(m['agent'])}</td></tr>" for m in misses)
            + "</table></div>")
        hrows = "".join(
            f"<tr><td>{'job search' if r['kind'] == 'collect' else esc(r['kind'])}</td><td>{esc(r['status'])}</td>"
            f"<td>{ago(r['locked_at'])}</td><td>{took(r)}</td><td class='muted'>{esc((r['error'] or '')[:120])}</td></tr>"
            for r in queue.history(engine))
        def inv_state(i) -> str:
            if i["used_at"]:
                return f"used by {esc(i['used_by'])}"
            if i["expires_at"] <= now():
                return "expired"
            return (f"open until {time.strftime('%d %b', time.localtime(i['expires_at']))} "
                    f"<form method='post' action='/admin/invites/{esc(i['code_hash'][:16])}/cancel' style='display:inline'>"
                    f"<button class='btn g'>Cancel</button></form>")
        irows = "".join(f"<tr><td>{esc(i['note'] or '–')}</td><td>{esc(i['email'] or 'any')}</td><td>{inv_state(i)}</td></tr>"
                        for i in inv)
        qrows = "".join(f"<tr><td>{esc(k)}</td>" + "".join(f"<td>{v.get(s, 0)}</td>" for s in ("queued", "running", "done", "failed"))
                        + f"<td>{last_fail[k]['recent'] if k in last_fail else 0}</td>"
                        + f"<td class='muted'>{esc(last_fail[k]['last'] or 'no error text') + (' (' + ago(last_fail[k]['at']) + ')' if last_fail[k]['at'] else '') if k in last_fail else ''}</td>"
                        + "</tr>" for k, v in sorted(q.items()))
        urows = "".join(
            f"<tr><td>{esc(u['email'])}</td><td>{'yes' if u['email_verified'] else 'no'}</td><td>{esc(u['role'])}</td>"
            f"<td>{time.strftime('%Y-%m-%d %H:%M', time.localtime(u['last_login'])) if u['last_login'] else '–'}</td>"
            f"<td><form method='post' action='/admin/users/{esc(u['id'])}/{'enable' if u['disabled'] else 'disable'}'>"
            f"<button class='btn g'>{'Switch on' if u['disabled'] else 'Switch off'}</button></form></td></tr>"
            for u in people)
        flash = (f'<div class="ok">{esc(msg[:300])}</div>' if msg else "") + (f'<div class="err">{esc(err[:300])}</div>' if err else "")
        return page("Admin", f"""{flash}{notes_card}<div class="card"><h3>Service</h3><p>{len(people)} users · {n_postings} jobs collected ·
          answered by <code>{esc(os.environ.get('HOSTNAME', 'api'))}</code></p>
          <table><tr><th>Queue</th><th>waiting</th><th>running</th><th>done</th><th>failed (all)</th><th>failed (24 h)</th><th>Last error</th></tr>{qrows}</table>
          <form method="post" action="/admin/retry-failed" style="margin:8px 0"><button class="btn g sm">↻ Retry failed tasks</button></form>
          {note_form}
          <p class="muted">Admins cannot read anyone's jobs, profile or key through this page.</p>
          <h3 style="margin-top:18px">Last job searches</h3><p class="muted">A new search starts every 30 minutes
          when the last one has finished. A task that hangs is stopped automatically and tried again.</p>
          <table><tr><th>Task</th><th>Status</th><th>Started</th><th>Took</th><th>Note</th></tr>{hrows or
          '<tr><td colspan=5>none yet</td></tr>'}</table>{orphan_html}</div>{coverage_html}{workers_html}{retry_html}{miss_html}
          <div class="card"><h3>Updates</h3><p class="muted">Installs the newest version of Job Hunter from GitHub
          on this server (a backup is made first; the site is away for about a minute).</p>
          <p>Running: <b>{esc(update_info()[0])}</b> · {esc(update_info()[1])}</p>
          <form method="post" action="/admin/update"><button>⬆ Update from GitHub</button></form></div>
          {api_keys_card()}
          <div class="card"><h3>Mailbox for sending emails</h3><p class="muted">Invites, account confirmations and
          password resets are sent from this Gmail (with a Gmail <b>app password</b>, stored encrypted).</p>
          <p>Sending from: <b>{esc(service_mailbox()[0]) or 'not set up: emails are not sent'}</b></p>
          <form method="post" action="/admin/mailbox"><input name="address" type="email" required placeholder="you@gmail.com"
          autocomplete="off"><input name="password" type="password" required autocomplete="off"
          placeholder="16-letter app password"><button>Save and check</button></form></div>
          <div class="card"><h3>Invite someone</h3><p class="muted">Every invite is a new code that works
          <b>once</b>, for 7 days, and only for the email you enter, so a forwarded link is useless. The link is
          emailed to them. New accounts are normal users (never admin) and use their own AI key; yours is never shared.</p>
          <form method="post" action="/admin/invites"><input name="note" placeholder="Who is it for (only you see this)"
          maxlength="100" required><input name="email" type="email" required placeholder="Their email">
          <button>Send invite</button></form>
          {'<table><tr><th>For</th><th>Email</th><th>Status</th></tr>' + irows + '</table>' if irows else ''}</div>
          <div class="card"><h3>Users</h3><table><tr><th>Email</th><th>Verified</th><th>Role</th><th>Last sign-in</th><th></th></tr>{urows}</table></div>""",
                    user)

    @app.post("/admin/invites", response_class=HTMLResponse)
    def admin_invite(request: Request, note: str = Form(...), email: str = Form("")):
        import secrets
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        email = email.strip().lower()
        if email and not EMAIL.match(email):
            return PlainTextResponse("That email address does not look right.", status_code=400)
        code = secrets.token_urlsafe(9)                       # 72 random bits, shown once, stored only as a hash
        with engine.begin() as conn:
            conn.execute(insert(invites).values(code_hash=code_hash(code), email=email, note=note.strip()[:100],
                                                created_by=user["id"], created_at=now(),
                                                expires_at=now() + 7 * 86400))
        log_event(user["id"], "invite created", request, note.strip()[:100])
        link = f"{auth.public_url()}/signup?invite={quote(code)}"
        sent = bool(email) and mail(email, "Your invite to Job Hunter",
                                    f"Hello {note.strip()},\n\n{user.get('name') or user['email']} invited you to Job Hunter, "
                                    f"which finds jobs that fit your profile every 30 minutes.\n\n"
                                    f"Create your account here (works once, for 7 days, only with this email "
                                    f"address):\n{link}\n\nThen fill in your profile and add your own AI key "
                                    f"for CVs and cover letters.\n")
        open_note = "" if signup_mode == "invite" else (
            '<div class="err">Sign-ups are switched off on this server (MULTI_SIGNUP). '
            'Set MULTI_SIGNUP=invite so this invite can be used.</div>')
        return page("Invite", f"""{open_note}<div class="card"><h3>Invite for {esc(note)}</h3>
          {('<div class="ok">Emailed to <b>' + esc(email) + '</b>. Nothing else to do.</div>') if sent else
           '<div class="err">The email could not be sent (set up the mailbox on the Admin page). Send this link yourself.</div>'}
          <p>It works once, for 7 days{(' and only for <b>' + esc(email) + '</b>') if email else ''}.</p>
          <p><input readonly value="{esc(link)}" style="width:100%"></p>
          <p class="muted">Code: <code>{esc(code)}</code>. It is not shown again.</p>
          <p><a href="/admin">Back</a></p></div>""", user)

    def api_keys_card() -> str:
        with engine.connect() as conn:
            hint = conn.execute(select(service_settings.c.hint).where(service_settings.c.name == "apikeys")).scalar() or ""
        have = set(hint.split(","))
        state = lambda k: "✅ saved" if k in have else "not set"          # noqa: E731
        return (f'<div class="card"><h3>Job search API keys</h3><p class="muted">Free keys that add jobs from many '
                f'job sites at once, for everyone (stored encrypted; each is asked every 6 hours with 6 search words, taken from every user in turn: about 1,450 calls a month per site). '
                f'<b>Adzuna</b>: register at developer.adzuna.com → "Application ID" and "Application Key" '
                f'({state("adzuna")}). <b>Jooble</b>: fill in the form at jooble.org/api/about, the key comes by email '
                f'({state("jooble")}). Leave a field empty to keep the saved key; type "remove" to delete it.</p>'
                f'<form method="post" action="/admin/apikeys">'
                f'<input name="adzuna_id" placeholder="Adzuna Application ID" autocomplete="off">'
                f'<input name="adzuna_key" type="password" placeholder="Adzuna Application Key" autocomplete="off">'
                f'<input name="jooble" type="password" placeholder="Jooble API key" autocomplete="off">'
                f'<button>Save keys</button></form></div>')

    @app.post("/admin/apikeys")
    def admin_apikeys(request: Request, adzuna_id: str = Form(""), adzuna_key: str = Form(""), jooble: str = Form("")):
        import json as _json
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        with engine.connect() as conn:
            sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "apikeys")).scalar()
        keys = {}
        if sealed:
            try:
                keys = _json.loads(box.open(sealed))
            except Exception:
                keys = {}
        for name, value in (("adzuna_id", adzuna_id), ("adzuna_key", adzuna_key), ("jooble", jooble)):
            value = value.strip()
            if value.lower() == "remove":
                keys.pop(name, None)
            elif value:
                if not re.fullmatch(r"[A-Za-z0-9_-]{4,100}", value):
                    return RedirectResponse("/admin?err=" + quote("That key does not look right (letters, digits, - and _ only)."),
                                            status_code=303)
                keys[name] = value
        hint = ",".join(k for k, ok in (("adzuna", keys.get("adzuna_id") and keys.get("adzuna_key")),
                                        ("jooble", keys.get("jooble"))) if ok)
        with engine.begin() as conn:
            conn.execute(delete(service_settings).where(service_settings.c.name == "apikeys"))
            if keys:
                conn.execute(insert(service_settings).values(name="apikeys", hint=hint, updated_at=now(),
                                                             value=box.seal(_json.dumps(keys))))
        log_event(user["id"], "job API keys saved", request, hint)
        return RedirectResponse("/admin?msg=" + quote("Keys saved. They are used from the next search (within 30 minutes)."),
                                status_code=303)

    @app.post("/admin/notes")
    def admin_leave_note(request: Request, text: str = Form("")):
        """The admin leaves a note for themselves; their assistant reads it out the next time it uses Job Hunter."""
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        from . import notes as notes_
        if not text.strip():
            return RedirectResponse("/admin?err=" + quote("The note is empty."), status_code=303)
        with as_user(engine, user["id"]) as conn:
            nid = notes_.leave(conn, user["id"], text)
        if nid is None:
            return RedirectResponse("/admin?err=" + quote(f"{notes_.MAX_OPEN} notes are already open."), status_code=303)
        log_event(user["id"], "note left", request)
        return RedirectResponse("/admin?msg=" + quote(f"Note n{nid} saved."), status_code=303)

    @app.post("/admin/notes/{note_id}/dismiss")
    def admin_dismiss_note(note_id: int, request: Request):
        """The admin closes one of their own notes without answering it."""
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        from . import notes as notes_
        with as_user(engine, user["id"]) as conn:
            gone = notes_.dismiss(conn, user["id"], note_id)
        if gone:
            log_event(user["id"], "note dismissed", request)
        return RedirectResponse("/admin?msg=" + quote("Note dismissed." if gone else "That note is not open."),
                                status_code=303)

    @app.post("/admin/retry-failed")
    def admin_retry_failed(request: Request):
        """Ask the worker to run failed tasks again (the web app may not touch other people's tasks)."""
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        with engine.begin() as conn:
            conn.execute(delete(service_settings).where(service_settings.c.name == "retry-failed"))
            conn.execute(insert(service_settings).values(name="retry-failed", value="1", updated_at=now()))
        log_event(user["id"], "retry failed tasks", request)
        return RedirectResponse("/admin?msg=" + quote("Failed tasks will run again within a minute."), status_code=303)

    @app.post("/admin/mailbox")
    def admin_mailbox(request: Request, address: str = Form(...), password: str = Form(...)):
        import json as _json
        import smtplib
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        address, password = address.strip().lower(), re.sub(r"\s", "", password)
        if not EMAIL.match(address) or not (8 <= len(password) <= 64):
            return PlainTextResponse("Please enter the Gmail address and its app password.", status_code=400)
        try:                                                  # log in once now, so a wrong password shows here
            with smtplib.SMTP_SSL(os.environ.get("MULTI_MAIL_HOST", "smtp.gmail.com"), 465, timeout=20) as smtp:
                smtp.login(address, password)
        except smtplib.SMTPAuthenticationError:
            return HTMLResponse(page("Mailbox", '<div class="err">Gmail did not accept this. Use an app password, '
                                     'not your normal password.</div><p><a href="/admin">Back</a></p>', user), status_code=400)
        except (smtplib.SMTPException, OSError):
            return HTMLResponse(page("Mailbox", '<div class="err">Gmail could not be reached. Try again in a minute.'
                                     '</div><p><a href="/admin">Back</a></p>', user), status_code=503)
        with engine.begin() as conn:
            conn.execute(delete(service_settings).where(service_settings.c.name == "mailbox"))
            conn.execute(insert(service_settings).values(
                name="mailbox", hint=address, updated_at=now(),
                value=box.seal(_json.dumps({"address": address, "password": password}))))
        log_event(user["id"], "service mailbox saved", request, address)
        return RedirectResponse("/admin", status_code=303)

    def update_dir():
        from pathlib import Path
        return Path(os.environ.get("MULTI_KEY_DIR", "data/multi"))

    def update_info() -> tuple[str, str]:
        """(version running, last update result) as written by the server's update script."""
        d = update_dir()
        read = lambda name: (d / name).read_text(encoding="utf-8").strip()[:200] if (d / name).is_file() else ""
        if (d / "update-request").is_file():
            return read("version.txt") or "unknown", "update requested: starts within a minute"
        return read("version.txt") or "unknown", read("update-status.txt") or "no update yet"

    @app.post("/admin/update")
    def admin_update(request: Request):
        """Ask the server to install the newest version (the server's own script does it, see deploy/update-watch.sh)."""
        user = current(request)
        if not user or user["role"] != "admin":
            return PlainTextResponse("not allowed", status_code=403)
        (update_dir() / "update-request").write_text(f"main {user['email']} {int(now())}\n", encoding="utf-8")
        log_event(user["id"], "update requested", request)
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/invites/{prefix}/cancel")
    def admin_invite_cancel(request: Request, prefix: str):
        user = current(request)
        if not user or user["role"] != "admin" or not re.fullmatch(r"[0-9a-f]{16}", prefix):
            return PlainTextResponse("not allowed", status_code=403)
        with engine.begin() as conn:
            conn.execute(update(invites).where(and_(invites.c.code_hash.like(prefix + "%"),
                                                    invites.c.used_at.is_(None))).values(expires_at=now()))
        log_event(user["id"], "invite cancelled", request)
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/users/{target}/{action}")
    def admin_toggle(request: Request, target: str, action: str):
        user = current(request)
        if not user or user["role"] != "admin" or action not in ("disable", "enable") or target == user["id"]:
            return PlainTextResponse("not allowed", status_code=403)
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == target).values(
                disabled=action == "disable", session_version=users.c.session_version + 1))
        log_event(user["id"], f"admin {action}", request, target)
        return RedirectResponse("/admin", status_code=303)

    @app.exception_handler(Exception)
    async def oops(request: Request, exc: Exception):                 # never show a stack trace to users
        log.exception("Error on %s", request.url.path)
        return HTMLResponse(page("Something went wrong", '<div class="card">Sorry, that did not work. '
                                 'Please try again in a moment.</div>'), status_code=500)

    app.state.engine = engine
    from .mcp import register as register_mcp
    mcp_card = register_mcp(app, engine, as_user, current, page, esc, auth.public_url, log_event, files)
    return app


def serve(host: str = "0.0.0.0", port: int = 8000) -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from .schema import migrate
    if os.environ.get("MULTI_MIGRATE_ON_START", "1") == "1":     # the owner login migrates; the app role cannot
        migrate(make_engine(database_url()))
    uvicorn.run(create_app(), host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")
