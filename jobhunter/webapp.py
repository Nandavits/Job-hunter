"""Job Hunter web app: several people use Job Hunter through the internet, each with their own data.

How it is built (simple and strictly separated):
  - this gateway is the only part reachable from outside: sign-up (invite code only), login, account settings
  - every user has their own folder  data/web/users/<id>/  with config/, data/, output/ and .env (their own AI
    key and Gmail app password). Nothing is shared between users.
  - every user gets their OWN dashboard program (the normal Job Hunter dashboard) on a private local port,
    started with JOBHUNTER_HOME=<their folder>. The gateway checks the login and forwards their requests to it.
    One user's pages can never read another user's files, because they are different programs and folders.
  - every 30 minutes the gateway runs the job search for each user who has set up their profile and AI key.
Start it with  python -m jobhunter webapp  (and a tunnel, see _START-WEBAPP.bat).
"""

import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import ROOT

log = logging.getLogger("jobhunter")

WEB_DIR = Path(os.environ.get("JOBHUNTER_WEB_DIR", ROOT / "data" / "web"))
FIRST_PORT = 8200
SESSION_DAYS = 14
RUN_EVERY_MIN = 30
GATEWAY_PATHS = ("/login", "/signup", "/logout", "/account", "/gw-static")
SECRET_ENV = re.compile(r"API_KEY|PASSWORD|TOKEN|SECRET|DATABASE_URL|GMAIL|TELEGRAM|JOBHUNTER_", re.I)


# --------------------------------------------------------------------------- users
def _path(name: str) -> Path:
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    return WEB_DIR / name


def secret() -> bytes:
    p = _path("secret.key")
    if not p.exists():
        p.write_bytes(secrets.token_bytes(32))
    return p.read_bytes()


def invite_code() -> str:
    p = _path("invite.txt")
    if not p.exists():
        p.write_text(secrets.token_urlsafe(9), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip()


def load_users() -> dict:
    try:
        return json.loads(_path("users.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_users(users: dict) -> None:
    tmp = _path("users.json.tmp")
    tmp.write_text(json.dumps(users, indent=1), encoding="utf-8")
    tmp.replace(_path("users.json"))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 300_000)
    return salt.hex() + ":" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split(":")
        return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), stored)
    except ValueError:
        return False


def home(uid: str) -> Path:
    if not re.fullmatch(r"u[0-9a-f]{12}", uid):
        raise ValueError("bad user id")
    return WEB_DIR / "users" / uid


def create_user(email: str, password: str) -> str:
    users = load_users()
    email = email.strip().lower()
    if any(u["email"] == email for u in users.values()):
        raise ValueError("This email already has an account.")
    uid = "u" + secrets.token_hex(6)
    port = FIRST_PORT + len(users)
    while any(u.get("port") == port for u in users.values()):
        port += 1
    users[uid] = {"email": email, "pw": hash_password(password), "created": time.strftime("%Y-%m-%d"),
                  "port": port}
    folder = home(uid)
    for sub in ("config", "data", "output"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    save_users(users)
    return uid


# --------------------------------------------------------------------------- sessions
def make_session(uid: str) -> str:
    expires = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(secret(), f"{uid}|{expires}".encode(), hashlib.sha256).hexdigest()
    return f"{uid}|{expires}|{sig}"


def read_session(value: str | None) -> str | None:
    try:
        uid, expires, sig = (value or "").split("|")
    except ValueError:
        return None
    good = hmac.new(secret(), f"{uid}|{expires}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, sig) or int(expires) < time.time() or uid not in load_users():
        return None
    return uid


class RateLimit:
    def __init__(self, tries: int = 8, window: int = 900):
        self.tries, self.window, self.seen = tries, window, {}

    def allow(self, key: str) -> bool:
        now = time.time()
        hits = [t for t in self.seen.get(key, []) if now - t < self.window]
        self.seen[key] = hits
        if len(hits) >= self.tries:
            return False
        hits.append(now)
        return True


# --------------------------------------------------------------------------- per-user settings
def user_env(uid: str) -> dict:
    """A clean environment for this user's programs: nothing of the owner's keys leaks in."""
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    env.update(JOBHUNTER_HOME=str(home(uid)), JOBHUNTER_WEB="1", PYTHONUTF8="1",
               JOBHUNTER_MODEL_CACHE=str(ROOT / "data" / "rag" / "model"))
    return env


def read_keys(uid: str) -> dict:
    out = {}
    try:
        for line in (home(uid) / ".env").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def save_keys(uid: str, values: dict) -> None:
    keys = read_keys(uid)
    for k, v in values.items():
        v = (v or "").strip()
        if v:                                         # empty field = keep the saved value
            keys[k] = re.sub(r"[\r\n]", "", v)
    path = home(uid) / ".env"
    path.write_text("".join(f"{k}={v}\n" for k, v in keys.items()), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def is_ready(uid: str) -> tuple[bool, list[str]]:
    missing = []
    if not (home(uid) / "config" / "profile.yaml").exists():
        missing.append("your profile")
    keys = read_keys(uid)
    if not (keys.get("ANTHROPIC_API_KEY") or keys.get("GEMINI_API_KEY")):
        missing.append("your AI key")
    return not missing, missing


# --------------------------------------------------------------------------- per-user programs
class Programs:
    """Each user's dashboard (started on demand) and their 30-minute job search."""

    def __init__(self):
        self.dash: dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()
        self.running: set[str] = set()

    def port(self, uid: str) -> int:
        return int(load_users()[uid]["port"])

    def dashboard(self, uid: str) -> int:
        port = self.port(uid)
        with self.lock:
            proc = self.dash.get(uid)
            if proc is None or proc.poll() is not None:
                logf = open(home(uid) / "data" / "dashboard.log", "a", encoding="utf-8")   # noqa: SIM115
                self.dash[uid] = subprocess.Popen(                                          # nosec B603
                    [sys.executable, "-m", "jobhunter", "dashboard", "--port", str(port), "--no-browser"],
                    cwd=str(ROOT), env=user_env(uid), stdout=logf, stderr=subprocess.STDOUT)
                for _ in range(40):                    # wait until it answers (up to ~10 s)
                    if _open(port):
                        break
                    time.sleep(0.25)
        return port

    def run_search(self, uid: str, wait: bool = False) -> bool:
        """One job search for one user (in the background unless wait). False when one is already running."""
        if uid in self.running or not is_ready(uid)[0]:
            return False
        self.running.add(uid)

        def work():
            try:
                with open(home(uid) / "data" / "web-run.log", "w", encoding="utf-8") as logf:
                    subprocess.run([sys.executable, "-m", "jobhunter", "run"], cwd=str(ROOT), env=user_env(uid),  # nosec B603
                                   stdout=logf, stderr=subprocess.STDOUT, timeout=65 * 60)
            except Exception as exc:
                log.warning("Search for %s failed: %s", uid, exc)
            finally:
                self.running.discard(uid)
                (home(uid) / "data" / "web-last-run.txt").write_text(time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")
        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()
        return True

    def scheduler(self):
        while True:
            for uid in list(load_users()):
                try:
                    last = (home(uid) / "data" / "web-last-run.txt").stat().st_mtime
                except OSError:
                    last = 0
                if time.time() - last > RUN_EVERY_MIN * 60:
                    self.run_search(uid, wait=True)      # one user after the other: gentle on the laptop and sites
            time.sleep(60)


def _open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------- pages
STYLE = """<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#1f2328}
input,textarea{width:100%;padding:8px;margin:4px 0 12px;box-sizing:border-box;font:inherit}
textarea{height:260px;font-family:ui-monospace,monospace;font-size:13px}
button{padding:9px 16px;background:#1f6feb;color:#fff;border:0;border-radius:6px;font:inherit;cursor:pointer}
.err{background:#ffebe9;padding:10px;border-radius:6px}.ok{background:#dafbe1;padding:10px;border-radius:6px}
.muted{color:#656d76;font-size:14px}.card{border:1px solid #d0d7de;border-radius:8px;padding:16px;margin:16px 0}
a{color:#0969da}</style>"""


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(title)} – Job Hunter</title>{STYLE}</head><body><h1>{html.escape(title)}</h1>"
            f"{body}</body></html>")


def create_gateway(programs: Programs | None = None, start_scheduler: bool = True):
    import httpx
    from fastapi import FastAPI, Form, Request
    from fastapi.responses import HTMLResponse, RedirectResponse, Response

    programs = programs or Programs()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    limiter = RateLimit()
    if start_scheduler:
        threading.Thread(target=programs.scheduler, daemon=True).start()

    def client_ip(request: Request) -> str:
        return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")

    def secure(request: Request) -> bool:
        return request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"

    def logged_in(request: Request) -> str | None:
        return read_session(request.cookies.get("jh_session"))

    def same_site(request: Request) -> bool:
        """POSTs must come from this site's own pages (no other website can submit for a user)."""
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        host = request.headers.get("host", "")
        return bool(origin) and re.match(rf"https?://{re.escape(host)}(/|$)", origin) is not None

    def login_response(request: Request, uid: str, to: str = "/") -> RedirectResponse:
        resp = RedirectResponse(to, status_code=303)
        resp.set_cookie("jh_session", make_session(uid), max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="strict", secure=secure(request))
        return resp

    @app.middleware("http")
    async def headers(request: Request, call_next):
        if request.method == "POST" and not same_site(request):
            return HTMLResponse("Refused: request from another website.", status_code=403)
        response = await call_next(request)
        response.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "same-origin", "Cache-Control": "no-store"})
        return response

    form_login = ("<form method=post><label>Email<input name=email type=email required></label>"
                  "<label>Password<input name=password type=password required></label><button>Sign in</button></form>"
                  "<p class=muted>No account yet? <a href='/signup'>Sign up with your invite code</a></p>")

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return page("Sign in", form_login)

    @app.post("/login")
    def login(request: Request, email: str = Form(...), password: str = Form(...)):
        if not limiter.allow(client_ip(request)):
            return HTMLResponse(page("Sign in", "<p class=err>Too many tries. Wait 15 minutes.</p>"), status_code=429)
        email = email.strip().lower()
        for uid, u in load_users().items():
            if u["email"] == email and check_password(password, u["pw"]):
                return login_response(request, uid)
        return HTMLResponse(page("Sign in", "<p class=err>Wrong email or password.</p>" + form_login), status_code=401)

    form_signup = ("<form method=post><label>Invite code<input name=invite required></label>"
                   "<label>Email<input name=email type=email required></label>"
                   "<label>Password (at least 10 characters)<input name=password type=password minlength=10 required>"
                   "</label><button>Create account</button></form>")

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page():
        return page("Create your account", form_signup)

    @app.post("/signup")
    def signup(request: Request, invite: str = Form(...), email: str = Form(...), password: str = Form(...)):
        if not limiter.allow(client_ip(request)):
            return HTMLResponse(page("Create your account", "<p class=err>Too many tries. Wait 15 minutes.</p>"),
                                status_code=429)
        if not hmac.compare_digest(invite.strip(), invite_code()):
            return HTMLResponse(page("Create your account", "<p class=err>Wrong invite code.</p>" + form_signup),
                                status_code=403)
        if len(password) < 10 or "@" not in email:
            return HTMLResponse(page("Create your account", "<p class=err>Use a real email and a password of at "
                                     "least 10 characters.</p>" + form_signup), status_code=400)
        try:
            uid = create_user(email, password)
        except ValueError as exc:
            return HTMLResponse(page("Create your account", f"<p class=err>{html.escape(str(exc))}</p>" + form_signup),
                                status_code=400)
        return login_response(request, uid, "/account")

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie("jh_session")
        return resp

    def account_html(uid: str, note: str = "") -> str:
        ready, missing = is_ready(uid)
        keys = read_keys(uid)
        prof = home(uid) / "config" / "profile.yaml"
        cfg = home(uid) / "config" / "config.yaml"
        last = (home(uid) / "data" / "web-last-run.txt")
        status = ("Searching now…" if uid in programs.running else
                  f"Last search: {last.read_text(encoding='utf-8')}" if last.exists() else "No search yet.")
        example = (ROOT / "config" / "profile.example.yaml").read_text(encoding="utf-8")
        prof_text = prof.read_text(encoding="utf-8") if prof.exists() else example
        cfg_text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        mask = lambda k: "saved ✔ (leave empty to keep)" if keys.get(k) else "not set"    # noqa: E731
        return page("Your Job Hunter", f"""{note}
<p>{'<b>Ready.</b> ' if ready else '<b>Still needed:</b> ' + ', '.join(missing) + '. '}{html.escape(status)}
{' <a href="/">Open your dashboard →</a>' if ready else ''} · <a href="/logout">Sign out</a></p>
<div class=card><h2>1. Your keys</h2><form method=post action="/account/keys">
<label>AI key (Google AI Studio, free: aistudio.google.com/apikey · or Anthropic) – {mask('GEMINI_API_KEY') if keys.get('GEMINI_API_KEY') else mask('ANTHROPIC_API_KEY')}
<input name=ai_key type=password autocomplete=off></label>
<label>Gmail address for job alerts (optional)<input name=gmail value="{html.escape(keys.get('GMAIL_ADDRESS', ''))}"></label>
<label>Gmail app password (optional, myaccount.google.com/apppasswords) – {mask('GMAIL_APP_PASSWORD')}
<input name=gmail_pw type=password autocomplete=off></label>
<button>Save keys</button></form>
<p class=muted>Stored only in your own folder. Never paste your normal Gmail password here.</p></div>
<div class=card><h2>2. Your profile (CV data)</h2><form method=post action="/account/profile">
<p class=muted>Paste your profile.yaml (from your Job Hunter folder) or edit the example. Only true facts.</p>
<textarea name=text>{html.escape(prof_text)}</textarea><button>Save profile</button></form></div>
<div class=card><h2>3. What to search (optional)</h2><form method=post action="/account/config">
<p class=muted>Paste your config.yaml to keep your own search settings; leave empty to use the standard one.</p>
<textarea name=text>{html.escape(cfg_text)}</textarea><button>Save settings</button></form></div>
<div class=card><h2>4. Search</h2><form method=post action="/account/run"><button>Search for jobs now</button></form>
<p class=muted>Runs by itself every 30 minutes. A first search takes 20–40 minutes.</p></div>""")

    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request):
        uid = logged_in(request)
        return HTMLResponse(account_html(uid)) if uid else RedirectResponse("/login", status_code=303)

    @app.post("/account/keys")
    def keys(request: Request, ai_key: str = Form(""), gmail: str = Form(""), gmail_pw: str = Form("")):
        uid = logged_in(request)
        if not uid:
            return RedirectResponse("/login", status_code=303)
        ai_key = ai_key.strip()
        values = {"GMAIL_ADDRESS": gmail, "GMAIL_APP_PASSWORD": gmail_pw.replace(" ", "")}
        if ai_key:
            values["GEMINI_API_KEY" if ai_key.startswith(("AIza", "AQ.")) else "ANTHROPIC_API_KEY"] = ai_key
        save_keys(uid, values)
        return HTMLResponse(account_html(uid, "<p class=ok>Keys saved.</p>"))

    def save_yaml(uid: str, name: str, text: str) -> str:
        from .checksettings import check_text
        text = text.replace("\r\n", "\n").strip() + "\n"
        if name == "config.yaml" and not text.strip():
            (home(uid) / "config" / name).unlink(missing_ok=True)
            return "<p class=ok>Using the standard search settings.</p>"
        if len(text) > 200_000:
            return "<p class=err>Too long.</p>"
        ok, lines = check_text(text) if name == "profile.yaml" else (True, [])
        try:
            import yaml
            yaml.safe_load(text)
        except Exception as exc:
            return f"<p class=err>Typing mistake: {html.escape(str(exc))[:300]}</p>"
        if not ok:
            return "<p class=err>" + "<br>".join(html.escape(x) for x in lines[:8]) + "</p>"
        (home(uid) / "config" / name).write_text(text, encoding="utf-8")
        return f"<p class=ok>{name} saved.</p>"

    @app.post("/account/profile")
    def profile(request: Request, text: str = Form("")):
        uid = logged_in(request)
        if not uid:
            return RedirectResponse("/login", status_code=303)
        return HTMLResponse(account_html(uid, save_yaml(uid, "profile.yaml", text)))

    @app.post("/account/config")
    def config(request: Request, text: str = Form("")):
        uid = logged_in(request)
        if not uid:
            return RedirectResponse("/login", status_code=303)
        return HTMLResponse(account_html(uid, save_yaml(uid, "config.yaml", text)))

    @app.post("/account/run")
    def run(request: Request):
        uid = logged_in(request)
        if not uid:
            return RedirectResponse("/login", status_code=303)
        started = programs.run_search(uid)
        note = ("<p class=ok>Search started. Your dashboard fills as it goes.</p>" if started else
                "<p class=err>A search is already running, or your profile/AI key is missing.</p>")
        return HTMLResponse(account_html(uid, note))

    # everything else: the user's own dashboard
    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def proxy(request: Request, path: str):
        uid = logged_in(request)
        if not uid:
            return RedirectResponse("/login", status_code=303)
        if not is_ready(uid)[0]:
            return RedirectResponse("/account", status_code=303)
        port = await _in_thread(programs.dashboard, uid)
        target = f"http://127.0.0.1:{port}/{path}"
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in ("content-type", "accept", "accept-language", "user-agent")}
        if request.method == "POST":              # already checked same_site above; tell the dashboard it is local
            headers["origin"] = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(timeout=180, follow_redirects=False) as client:
            r = await client.request(request.method, target, params=request.query_params,
                                     content=await request.body(), headers=headers)
        out = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "content-disposition", "location")}
        if "location" in out:
            out["location"] = re.sub(r"^https?://127\.0\.0\.1:\d+", "", out["location"])
        body = r.content
        if r.headers.get("content-type", "").startswith("text/html"):
            body = body.replace(b"</body>", b"<p style='text-align:center;margin:24px'><a href='/account'>Your account "
                                b"&amp; settings</a> &middot; <a href='/logout'>Sign out</a></p></body>")
        return Response(content=body, status_code=r.status_code, headers=out)

    return app


async def _in_thread(fn, *args):
    import asyncio
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


def serve(port: int = 8100) -> None:
    import uvicorn
    print(f"Job Hunter web app on http://127.0.0.1:{port}  ·  invite code: {invite_code()}")
    uvicorn.run(create_gateway(), host="127.0.0.1", port=port, log_level="warning", proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")
