"""Job Hunter for many users: queue, collect-once/match-per-user, budget, login, isolation, GDPR."""
import os
import json
import time
from datetime import date

import pytest
from sqlalchemy import func, select

from jobhunter.models import Job
from jobhunter.multiuser import queue, schema
from jobhunter.multiuser.collect import run_collect, run_match, save_postings, use_budget
from jobhunter.multiuser.files import LocalFiles, check_key
from jobhunter.multiuser.security import (SecretBox, check_password, hash_password, make_session, sign, unsign)

PROFILE = """personal:
  first_name: Asha
  last_name: Rao
skills:
  - Python
  - SQL
"""
CONFIG = """search:
  from_profile: false
  title_keywords: [data engineer]
  min_score: 0
  locations: [berlin]
  anywhere_in_germany: true
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MULTI_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("MULTI_SIGNUP", "invite")
    monkeypatch.setenv("MULTI_PUBLIC_URL", "http://testserver")
    monkeypatch.delenv("MULTI_MAIL_FROM", raising=False)
    url = os.environ.get("MULTI_TEST_PG_URL") or f"sqlite:///{tmp_path / 'multi.db'}"
    engine = schema.make_engine(url)
    if url.startswith("postgresql"):
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    schema.migrate(engine)
    return engine, LocalFiles(tmp_path / "files"), SecretBox(), tmp_path


def add_user(engine, email, profile=PROFILE, config=CONFIG, region="germany"):
    from jobhunter.multiuser.security import new_id
    uid = new_id()
    with engine.begin() as conn:
        conn.execute(schema.users.insert().values(
            id=uid, email=email, name="", password_hash=hash_password("correct horse 42"), email_verified=True,
            role="user", session_version=1, region=region, matched_upto=0, daily_tailor_limit=2, disabled=False,
            created_at=time.time()))
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=profile, config_yaml=config))
    return uid


def job(n, title="Data Engineer", desc="We use Python and SQL every day. " * 10):
    return Job(source="greenhouse", external_id=str(n), company=f"Acme {n}", title=title,
               url=f"https://example.com/{n}", location="Berlin", description=desc)


# ------------------------------------------------------------------ security
def test_passwords_and_tokens(env):
    stored = hash_password("correct horse 42")
    assert stored.startswith("scrypt$") and check_password("correct horse 42", stored)
    assert not check_password("wrong", stored)
    token = sign({"u": "u1"}, "verify", 60)
    assert unsign(token, "verify")["u"] == "u1"
    assert unsign(token, "reset") is None                  # a verify link is not a reset link
    assert unsign(token[:-2] + "xx", "verify") is None      # forged
    assert unsign(sign({"u": "u1"}, "verify", -1), "verify") is None   # expired
    box = SecretBox()
    sealed = box.seal("sk-ant-secret")
    assert "secret" not in sealed and box.open(sealed) == "sk-ant-secret"


def test_old_web_app_passwords_still_work(env):
    from jobhunter import webapp
    old = webapp.hash_password("old password 1")
    assert check_password("old password 1", "pbkdf2$" + old)


def test_file_keys_cannot_escape(env):
    _, files, _, _ = env
    with pytest.raises(ValueError):
        check_key("users/u0123456789abcdef/../../etc/passwd")
    with pytest.raises(ValueError):
        files.put("other/place.txt", b"x")
    files.put("users/u0123456789abcdef/docs/a.pdf", b"pdf")
    assert files.get("users/u0123456789abcdef/docs/a.pdf") == b"pdf"
    assert files.delete_prefix("users/u0123456789abcdef/") == 1


# ------------------------------------------------------------------ queue
def test_queue_claims_each_task_once_and_retries(env):
    engine = env[0]
    with engine.begin() as conn:
        a = queue.enqueue(conn, "match", {}, None, dedupe_key="k1")
        assert queue.enqueue(conn, "match", {}, None, dedupe_key="k1") is None      # idempotent
        queue.enqueue(conn, "collect", {}, None, priority=1)
    first = queue.claim(engine, "w1")
    assert first["kind"] == "collect"                                              # priority first
    second = queue.claim(engine, "w2")
    assert second["id"] == a and queue.claim(engine, "w3") is None
    assert queue.fail(engine, second, "boom") == "queued"
    assert queue.claim(engine, "w1") is None                                       # waits before retrying
    queue.done(engine, first["id"])
    assert queue.counts(engine)["collect"]["done"] == 1


def test_dead_worker_task_is_taken_over(env):
    engine = env[0]
    with engine.begin() as conn:
        queue.enqueue(conn, "match", {}, None)
    task = queue.claim(engine, "w1")
    with engine.begin() as conn:
        conn.execute(schema.tasks.update().values(locked_at=time.time() - 3600))
    assert queue.requeue_stale(engine) == 1
    assert queue.claim(engine, "w2")["id"] == task["id"]


def test_schedule_queues_one_collect_however_many_workers(env):
    from jobhunter.multiuser.worker import schedule_due
    engine = env[0]
    assert schedule_due(engine) is True
    assert schedule_due(engine) is False and schedule_due(engine) is False
    assert queue.counts(engine)["collect"]["queued"] == 1


# ------------------------------------------------------------------ collect once, match per user
def test_collect_once_for_everybody_then_match_each_user(env):
    engine = env[0]
    a = add_user(engine, "a@example.com")
    b = add_user(engine, "b@example.com", config=CONFIG.replace("data engineer", "nurse"))
    calls = []

    def fake_collect(settings, keep=None, session=None):
        calls.append(settings)
        return [job(1), job(2), job(3, title="Nurse"), job(4, title="Chef")]

    result = run_collect(engine, collect=fake_collect)
    assert len(calls) == 1                             # ONE search for both users
    title_ok = calls[0].search["_title_ok"]            # careers sites skip unwanted roles before opening pages
    assert title_ok(job(3, title="Nurse")) and title_ok(job(1)) and not title_ok(job(4, title="Chef"))
    assert set(result["took"]) == {"germany", "ad texts"}
    assert result["new"] == 3                          # the chef job nobody wants is not stored
    assert run_collect(engine, collect=fake_collect)["new"] == 0          # stored once
    ra, rb = run_match(engine, a), run_match(engine, b)
    assert ra["kept"] == 2 and rb["kept"] == 1
    assert run_match(engine, a)["scored"] == 0         # only new postings are scored next time
    with engine.connect() as conn:
        mine = {r[0] for r in conn.execute(select(schema.matches.c.posting_uid).where(schema.matches.c.user_id == a))}
    assert job(3, title="Nurse").uid not in mine


def test_match_queues_the_ai_check_only_with_a_key(env):
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    b = add_user(engine, "b@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    save_postings(engine, [job(1), job(2)], "germany")
    run_match(engine, a), run_match(engine, b)
    with engine.connect() as conn:
        kinds = [(t.kind, t.user_id) for t in conn.execute(select(schema.tasks).where(schema.tasks.c.kind != "match"))]
    assert kinds == [("fitcheck", a)]                  # the AI reads the ads first; it queues the CVs


def test_daily_budget(env):
    engine = env[0]
    a = add_user(engine, "a@example.com")
    assert use_budget(engine, a) and use_budget(engine, a)
    assert not use_budget(engine, a)                   # limit 2 per day


def test_tailor_uses_own_key_and_stores_files(env):
    from types import SimpleNamespace
    from jobhunter.multiuser.tailoring import run_tailor
    engine, files, box, tmp = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("my-own-key-123456789"), hint=""))
    save_postings(engine, [job(1)], "germany")
    run_match(engine, a)
    seen = {}

    def fake_tailor(profile, job, api_key="", model="", language="en", **_):
        seen["key"] = api_key
        return SimpleNamespace(letter_paragraphs=["Hi"], engine="fake")

    def fake_docs(profile, t, job, out, make_pdf=True):
        (out / "cv.pdf").write_bytes(b"%PDF cv")
        (out / "letter.pdf").write_bytes(b"%PDF letter")
        return {"cv_pdf": str(out / "cv.pdf"), "letter_pdf": str(out / "letter.pdf")}

    import jobhunter.multiuser.tailoring as tl
    import jobhunter.humanize as hz
    orig = hz.humanize_paragraphs
    hz.humanize_paragraphs = lambda p, *a, **k: p
    try:
        out = run_tailor(engine, files, box, a, job(1).uid, tailor_fn=fake_tailor, documents_fn=fake_docs)
    finally:
        hz.humanize_paragraphs = orig
    assert seen["key"] == "my-own-key-123456789"
    assert all(f.startswith(f"users/{a}/docs/") for f in out["files"])
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "prepared"
    assert tl  # module imported


# ------------------------------------------------------------------ the web app
@pytest.fixture()
def client(env):
    from fastapi.testclient import TestClient
    from jobhunter.multiuser.api import create_app
    engine, files, box, tmp = env
    c = TestClient(create_app(engine=engine, files=files, box=box))
    c.headers["origin"] = "http://testserver"
    return c, engine, tmp


def verify_link(tmp):
    text = (tmp / "keys" / "outbox.log").read_text()
    return "/verify" + text.rsplit("/verify", 1)[1].split()[0]


def make_invite(engine, email="", code=None, days=7):
    import hashlib, secrets
    code = code or secrets.token_urlsafe(9)
    with engine.begin() as conn:
        conn.execute(schema.invites.insert().values(code_hash=hashlib.sha256(code.encode()).hexdigest(), email=email,
                                                    note="test", created_at=time.time(),
                                                    expires_at=time.time() + days * 86400))
    return code


def sign_up(c, tmp, email="new@example.com"):
    r = c.post("/signup", data={"email": email, "password": "a long password 1",
                                "invite": make_invite(c.app.state.engine)},
               follow_redirects=False)
    assert r.status_code == 303
    return c.get(verify_link(tmp), follow_redirects=False)


def test_signup_needs_invite_and_email_verification(client):
    c, engine, tmp = client
    r = c.post("/signup", data={"email": "x@example.com", "password": "a long password 1", "invite": "nope"})
    assert r.status_code == 400
    c.post("/signup", data={"email": "x@example.com", "password": "a long password 1",
                            "invite": make_invite(engine)})
    r = c.post("/login", data={"email": "x@example.com", "password": "a long password 1"})
    assert r.status_code == 403 and "confirm" in r.text           # not verified yet
    r = c.get(verify_link(tmp), follow_redirects=False)
    assert r.status_code == 303 and "jh" in r.cookies
    assert c.get("/").status_code == 200 and "My jobs" in c.get("/").text


def test_login_rate_limit(client):
    c, engine, tmp = client
    add_user(engine, "a@example.com")
    for _ in range(8):
        assert c.post("/login", data={"email": "a@example.com", "password": "wrong"}).status_code == 401
    r = c.post("/login", data={"email": "a@example.com", "password": "correct horse 42"})
    assert r.status_code == 429


def test_forms_from_other_sites_are_refused(client):
    c, engine, tmp = client
    r = c.post("/login", data={"email": "a@example.com", "password": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_users_only_see_their_own_jobs_and_files(client):
    c, engine, tmp = client
    sign_up(c, tmp, "one@example.com")
    with engine.connect() as conn:
        one = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "one@example.com")).scalar()
    other = add_user(engine, "two@example.com")
    save_postings(engine, [job(7, title="Secret Job At Other")], "germany")
    with engine.begin() as conn:
        conn.execute(schema.matches.insert().values(user_id=other, posting_uid=job(7).uid, score=90, status="prepared",
                                                    cv_key=f"users/{other}/docs/x/cv.pdf", matched_at=time.time()))
    assert "Secret Job At Other" not in c.get("/").text
    assert c.get(f"/jobs/{job(7).uid}/file/cv").status_code == 404
    c.post(f"/jobs/{job(7).uid}/status", data={"status": "rejected"})
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status).where(schema.matches.c.user_id == other)).scalar() == "prepared"
    assert one


def test_profile_key_export_and_delete(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    assert "first_name" in c.get("/account").text
    r = c.post("/account/profile", data={"text": PROFILE})
    assert "Profile%20saved" in r.headers.get("location", "") or r.status_code in (200, 303)
    c.post("/account/key", data={"key": "sk-ant-api03-abcdefghijklmnop1234"})
    page = c.get("/account").text
    assert "…1234" in page and "abcdefghijklmnop" not in page          # never shown again
    with engine.connect() as conn:
        sealed = conn.execute(select(schema.secrets_table.c.value)).scalar()
    assert "abcdefghijklmnop" not in sealed                            # encrypted in the database
    data = c.get("/account/export").json()
    assert data["profile"]["profile_yaml"] == PROFILE and "password_hash" not in data["account"]
    r = c.post("/account/delete", data={"confirm": "DELETE"}, follow_redirects=False)
    assert r.status_code == 303
    with engine.connect() as conn:
        assert conn.execute(select(schema.users)).first() is None
        assert conn.execute(select(schema.profiles)).first() is None
        assert conn.execute(select(schema.user_secrets if hasattr(schema, "user_secrets") else schema.secrets_table)).first() is None


def test_password_reset_ends_old_sessions(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    old_cookie = c.cookies.get("jh")
    c.post("/forgot", data={"email": "new@example.com"})
    text = (tmp / "keys" / "outbox.log").read_text()
    token = text.rsplit("/reset?t=", 1)[1].split()[0]
    r = c.post("/reset", data={"t": token, "password": "another long pw 9"}, follow_redirects=False)
    assert "Password%20changed" in r.headers["location"]
    c.cookies.set("jh", old_cookie)
    assert c.get("/", follow_redirects=False).status_code == 303       # old session no longer valid
    r = c.post("/reset", data={"t": token, "password": "third long pw 99"}, follow_redirects=False)
    assert "not%20valid" in r.headers["location"]                      # a reset link works once


def test_google_sign_in_checks(env, monkeypatch):
    from jobhunter.multiuser import auth
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    good = {"iss": "https://accounts.google.com", "aud": "cid", "exp": time.time() + 60, "nonce": "n",
            "sub": "123", "email": "A@Example.com", "email_verified": True, "name": "A"}
    assert auth.check_claims(good, "n")["email"] == "a@example.com"
    for bad in ({"aud": "other"}, {"iss": "evil"}, {"exp": 1}, {"nonce": "x"}, {"email_verified": False}):
        with pytest.raises(ValueError):
            auth.check_claims({**good, **bad}, "n")


def test_google_flow_creates_account_with_invite(client, monkeypatch):
    import base64
    import json
    c, engine, tmp = client
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    r = c.get("/auth/google", follow_redirects=False)
    assert r.headers["location"].startswith("https://accounts.google.com/")
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(r.headers["location"]).query)
    claims = {"iss": "accounts.google.com", "aud": "cid", "exp": time.time() + 60, "nonce": q["nonce"][0],
              "sub": "g-42", "email": "g@example.com", "email_verified": True, "name": "Gee"}
    token = "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".y"

    class Http:
        @staticmethod
        def post(url, data=None, timeout=None):
            assert data["code_verifier"] and data["code"] == "abc"
            return type("R", (), {"status_code": 200, "json": lambda self: {"id_token": token}})()

    c.app.state  # app exists
    from jobhunter.multiuser.api import create_app
    from fastapi.testclient import TestClient
    app = create_app(engine=engine, files=LocalFiles(tmp / "files"), box=SecretBox(), http=Http)
    c2 = TestClient(app)
    c2.headers["origin"] = "http://testserver"
    c2.cookies.set("jh_oauth", r.cookies.get("jh_oauth") or c.cookies.get("jh_oauth"))
    r = c2.get(f"/auth/google/callback?code=abc&state={q['state'][0]}", follow_redirects=False)
    assert r.headers["location"] == "/signup/google"
    r = c2.post("/signup/google", data={"invite": make_invite(engine, email="")}, follow_redirects=False)
    assert r.headers["location"].startswith("/account")
    with engine.connect() as conn:
        row = conn.execute(select(schema.users)).mappings().one()
    assert row["google_sub"] == "g-42" and row["email_verified"] and not row["password_hash"]


def test_healthz_and_admin_hidden(client):
    c, engine, tmp = client
    assert c.get("/healthz").text == "ok" and c.get("/readyz").text == "ready"
    sign_up(c, tmp)
    assert c.get("/admin").status_code == 404
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    assert "Queue" in c.get("/admin").text


# ------------------------------------------------------------------ PostgreSQL row-level security
@pytest.mark.skipif(not os.environ.get("MULTI_TEST_PG_URL"), reason="needs a PostgreSQL test database")
def test_database_itself_hides_other_users_rows(env):
    from sqlalchemy import create_engine, text
    engine = env[0]
    a, b = add_user(engine, "a@example.com"), add_user(engine, "b@example.com")
    save_postings(engine, [job(1)], "germany")
    with engine.begin() as conn:
        for u in (a, b):
            conn.execute(schema.matches.insert().values(user_id=u, posting_uid=job(1).uid, score=1, status="new"))
        conn.exec_driver_sql("ALTER ROLE jobhunter_app LOGIN PASSWORD 'apppw'")
    app_url = os.environ["MULTI_TEST_PG_URL"].replace("//", "//jobhunter_app:apppw@", 1).split("@", 1)
    app_url = app_url[0] + "@" + app_url[1].split("@")[-1]
    app = create_engine(app_url)
    with schema.as_user(app, a) as conn:
        rows = conn.execute(text("SELECT user_id FROM matches")).all()      # no WHERE: the database filters
    assert [r[0] for r in rows] == [a]
    with app.connect() as conn:                                              # no user set: nothing at all
        assert conn.execute(text("SELECT count(*) FROM matches")).scalar() == 0
    with pytest.raises(Exception):
        with schema.as_user(app, a) as conn:                                 # cannot write rows for b
            conn.execute(schema.matches.insert().values(user_id=b, posting_uid="zzz", score=1, status="new"))


@pytest.mark.skipif(not os.environ.get("MULTI_TEST_PG_URL"), reason="needs a PostgreSQL test database")
def test_web_app_works_as_the_restricted_database_role(env):
    """The API runs as jobhunter_app (RLS applies, cannot change tables): every page must still work."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from jobhunter.multiuser.api import create_app
    engine, files, box, tmp = env
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER ROLE jobhunter_app LOGIN PASSWORD 'apppw'")
    base = os.environ["MULTI_TEST_PG_URL"]
    app_engine = create_engine(base.replace("://jobhunter@", "://jobhunter_app:apppw@"))
    save_postings(engine, [job(1)], "germany")
    c = TestClient(create_app(engine=app_engine, files=files, box=box))
    c.headers["origin"] = "http://testserver"
    sign_up(c, tmp)
    assert c.post("/account/profile", data={"text": PROFILE}, follow_redirects=False).status_code == 303
    assert c.post("/account/key", data={"key": "sk-ant-api03-abcdefghijklmnop1234"},
                  follow_redirects=False).status_code == 303
    assert c.post("/account/search-now", follow_redirects=False).status_code == 303
    with engine.connect() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
    run_match(engine, uid)                                  # the worker (owner role) scores the job
    page = c.get("/").text
    assert "Data Engineer" in page
    assert c.post(f"/jobs/{job(1).uid}/status", data={"status": "applied"}, follow_redirects=False).status_code == 303
    assert c.get("/account/export").status_code == 200
    assert c.post("/account/delete", data={"confirm": "DELETE"}, follow_redirects=False).status_code == 303
    with engine.connect() as conn:
        assert conn.execute(select(schema.users)).first() is None


# ------------------------------------------------------------------ job-alert emails from your own Gmail
def test_alert_emails_read_only_for_users_with_a_mailbox(env, monkeypatch):
    import json
    import jobhunter.collectors as col
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    add_user(engine, "b@example.com")                       # no mailbox: never read
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(
            user_id=a, name="mailbox", hint="a@gmail.com",
            value=box.seal(json.dumps({"address": "a@gmail.com", "password": "abcdabcdabcdabcd"}))))
    monkeypatch.setattr(col, "fill_missing_descriptions", lambda *a, **k: None)
    seen = []

    def fake_mail(cfg, address, password):
        seen.append((address, password))
        return [job(7, title="Data Engineer")]

    result = run_collect(engine, collect=lambda s, keep=None, session=None: [], box=box, fetch_mail=fake_mail,
                         session=object())
    assert seen == [("a@gmail.com", "abcdabcdabcdabcd")] and result["mail"] == 1
    assert run_match(engine, a)["kept"] == 1                # the LinkedIn job lands in a's list

    def broken(cfg, address, password):
        raise OSError("gmail down")
    assert run_collect(engine, collect=lambda s, keep=None, session=None: [], box=box, fetch_mail=broken,
                       session=object())["mail"] == 0       # a broken mailbox never stops the search


def test_mailbox_form_checks_gmail_then_stores_it_encrypted(client, monkeypatch):
    import imaplib
    c, engine, tmp = client
    sign_up(c, tmp)
    assert "Job-alert emails" in c.get("/account").text

    class Imap:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, address, password):
            if password != "abcdefghijklmnop":
                raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
    monkeypatch.setattr(imaplib, "IMAP4_SSL", Imap)
    r = c.post("/account/mailbox", data={"address": "me@gmail.com", "password": "wrong-one"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = c.post("/account/mailbox", data={"address": "Me@Gmail.com", "password": "abcd efgh ijkl mnop"},
               follow_redirects=False)
    assert "msg=" in r.headers["location"]
    with engine.connect() as conn:
        row = conn.execute(select(schema.secrets_table).where(schema.secrets_table.c.name == "mailbox")).mappings().one()
    assert row["hint"] == "me@gmail.com" and "abcdefghijklmnop" not in row["value"]     # stored encrypted
    assert "me@gmail.com" in c.get("/account").text
    c.post("/account/mailbox/delete")
    with engine.connect() as conn:
        assert conn.execute(select(schema.secrets_table).where(schema.secrets_table.c.name == "mailbox")).first() is None


def test_invites_work_once_only_for_their_email_and_can_be_cancelled(client):
    c, engine, tmp = client
    pw = "a long password 1"
    code = make_invite(engine, email="friend@example.com")
    r = c.post("/signup", data={"email": "stranger@example.com", "password": pw, "invite": code})
    assert r.status_code == 400                                     # forwarded link: wrong email
    r = c.post("/signup", data={"email": "Friend@example.com", "password": pw, "invite": code}, follow_redirects=False)
    assert r.status_code == 303
    r = c.post("/signup", data={"email": "friend2@example.com", "password": pw, "invite": code})
    assert r.status_code == 400                                     # used: dead
    open_code = make_invite(engine)
    c.post("/signup", data={"email": "a1@example.com", "password": pw, "invite": open_code}, follow_redirects=False)
    assert c.post("/signup", data={"email": "a2@example.com", "password": pw, "invite": open_code}).status_code == 400
    old = make_invite(engine, days=-1)
    assert c.post("/signup", data={"email": "a3@example.com", "password": pw, "invite": old}).status_code == 400
    with engine.connect() as conn:
        emails = {r[0] for r in conn.execute(select(schema.users.c.email))}
    assert emails == {"friend@example.com", "a1@example.com"}


def test_admin_creates_invite_shown_once_and_stored_hashed(client):
    c, engine, tmp = client
    sign_up(c, tmp, "boss@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    r = c.post("/admin/invites", data={"note": "Priya", "email": "priya@example.com"})
    assert r.status_code == 200 and "/signup?invite=" in r.text
    import re
    code = re.search(r"<code>([^<]+)</code>", r.text).group(1)
    with engine.connect() as conn:
        row = conn.execute(select(schema.invites).where(schema.invites.c.note == "Priya")).mappings().one()
    assert code not in row["code_hash"] and row["email"] == "priya@example.com"
    assert "Priya" in c.get("/admin").text and "Cancel" in c.get("/admin").text
    c.post(f"/admin/invites/{row['code_hash'][:16]}/cancel")
    assert "expired" in c.get("/admin").text
    assert "invite=" in c.get(f"/signup?invite={code}").text or code in c.get(f"/signup?invite={code}").text


# ------------------------------------------------------------------ expired jobs leave the lists
def test_expired_jobs_leave_open_lists_but_applied_ones_stay(env, monkeypatch):
    from datetime import date, timedelta
    from jobhunter import linkcheck
    from jobhunter.multiuser.expiry import close_expired
    engine = env[0]
    a = add_user(engine, "a@example.com")
    old = job(1); old.posted_at = (date.today() - timedelta(days=90)).isoformat()
    fresh = job(2); fresh.posted_at = date.today().isoformat()
    closed = job(3); closed.apply_url = "https://boards.greenhouse.io/acme/jobs/333"
    applied = job(4); applied.posted_at = (date.today() - timedelta(days=90)).isoformat()
    save_postings(engine, [old, fresh, closed, applied], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == applied.uid).values(status="applied"))
    monkeypatch.setattr(linkcheck, "is_closed", lambda s, url, cache: url.endswith("/333"))
    monkeypatch.setattr(linkcheck, "ad_state", lambda s, url: None)
    result = close_expired(engine, session=object(), pause=0)
    with engine.connect() as conn:
        status = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)).all())
    assert status[old.uid] == "skipped" and status[closed.uid] == "skipped"
    assert status[fresh.uid] == "new" and status[applied.uid] == "applied"
    assert result["too_old"] == 1 and result["closed"] == 1
    calls = []
    monkeypatch.setattr(linkcheck, "is_closed", lambda s, url, cache: calls.append(url))
    close_expired(engine, session=object(), pause=0)
    assert calls == []                                       # checked jobs wait 12 hours


def test_a_job_reopened_by_hand_is_not_closed_for_its_age(env):
    """28 Dec 2026: a 9 days old job was opened again on purpose and closed by the 7-day rule minutes later."""
    from datetime import date, timedelta
    from jobhunter.multiuser.expiry import close_expired
    engine = env[0]
    add_user(engine, "a@example.com")
    uid = add_user(engine, "b@example.com")
    old = job(1); old.posted_at = (date.today() - timedelta(days=90)).isoformat()
    save_postings(engine, [old], "germany")
    run_match(engine, uid)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().values(notes="[2026-12-28 09:50] status: skipped → new (by the assistant)"))
    assert close_expired(engine, checks=0)["too_old"] == 0
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "new"


def test_linkedin_ad_gone_counts_only_the_second_time(env, monkeypatch):
    from jobhunter import linkcheck
    from jobhunter.multiuser import expiry
    engine = env[0]
    a = add_user(engine, "a@example.com")
    li = job(5); li.url = "https://www.linkedin.com/jobs/view/4489745117/"
    save_postings(engine, [li], "germany")
    run_match(engine, a)
    monkeypatch.setattr(linkcheck, "is_closed", lambda s, url, cache: None)
    monkeypatch.setattr(linkcheck, "ad_state", lambda s, url: "gone")
    expiry.close_expired(engine, session=object(), pause=0)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "new"
    monkeypatch.setattr(expiry, "RECHECK", -1)
    expiry.close_expired(engine, session=object(), pause=0)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "skipped"


def test_admin_mailbox_then_invite_is_emailed_and_signup_needs_no_second_confirmation(client, monkeypatch):
    import smtplib
    c, engine, tmp = client
    sign_up(c, tmp, "boss@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    sent = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, address, password):
            if password != "abcdefghijklmnop":
                raise smtplib.SMTPAuthenticationError(535, b"no")
        def send_message(self, msg): sent.append(msg)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Smtp)
    assert c.post("/admin/mailbox", data={"address": "boss@gmail.com", "password": "wrong-pass"}).status_code == 400
    r = c.post("/admin/mailbox", data={"address": "boss@gmail.com", "password": "abcd efgh ijkl mnop"},
               follow_redirects=False)
    assert r.status_code == 303 and "boss@gmail.com" in c.get("/admin").text
    with engine.connect() as conn:
        assert "abcdefghijklmnop" not in conn.execute(select(schema.service_settings.c.value)).scalar()
    r = c.post("/admin/invites", data={"note": "Friend", "email": "friend@example.com"})
    assert "Emailed to" in r.text and sent[-1]["To"] == "friend@example.com"
    import re
    code = re.search(r"invite=([\w-]+)", sent[-1].get_content()).group(1)
    c2 = type(c)(c.app)
    c2.headers["origin"] = "http://testserver"
    r = c2.post("/signup", data={"email": "friend@example.com", "password": "a long password 1", "invite": code},
                follow_redirects=False)
    assert r.headers["location"].startswith("/account")          # in straight away: the invite proved the email
    with engine.connect() as conn:
        row = conn.execute(select(schema.users).where(schema.users.c.email == "friend@example.com")).mappings().one()
    assert row["email_verified"] and row["role"] == "user"        # never admin


# ------------------------------------------------------------------ AI fit check: jobs asking for more leave the list
class FakeAI:
    """Answers like the AI: Databricks required (missing) for job 1, everything fine for job 2."""
    def __init__(self):
        self.calls = 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        ad = kw["messages"][0]["content"]
        missing = "Acme 1" in ad
        data = {"requirements": [{"skill": "Python", "required": True, "candidate_has": True},
                                 {"skill": "Databricks", "required": True, "candidate_has": not missing}],
                "min_years": 5 if "Acme 3" in ad else 1, "german_level": "none", "all_required_needed": True}
        block = type("B", (), {"type": "tool_use", "input": data})()
        return type("M", (), {"content": [block]})()


def test_fit_check_hides_jobs_asking_for_more_and_reads_each_ad_once(env):
    from jobhunter.multiuser.fitcheck import run_fitcheck
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com", config=CONFIG + "  max_years_experience: 2\n")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    save_postings(engine, [job(1), job(2), job(3)], "germany")
    run_match(engine, a)
    ai = FakeAI()
    result = run_fitcheck(engine, box, a, client=ai)
    with engine.connect() as conn:
        rows = {r.posting_uid: r for r in conn.execute(select(schema.matches).where(schema.matches.c.user_id == a))}
    assert rows[job(1).uid].status == "skipped" and "Databricks" in rows[job(1).uid].excluded_reason
    assert rows[job(3).uid].status == "skipped" and "5+ years" in rows[job(3).uid].excluded_reason
    assert rows[job(2).uid].status == "new" and "All required skills: yes" in rows[job(2).uid].ai_summary
    assert result["read"] == 3 and result["hidden"] == 2
    with engine.connect() as conn:                               # CV only for the job that passed
        tailor = [t.payload for t in conn.execute(select(schema.tasks).where(schema.tasks.c.kind == "tailor"))]
    assert [json.loads(t) for t in tailor] == [{"posting": job(2).uid, "auto": True}]
    run_fitcheck(engine, box, a, client=ai)
    assert ai.calls == 3                                         # each ad read once
    with engine.begin() as conn:                                 # settings change later: a skipped job stays skipped
        conn.execute(schema.profiles.update().values(config_yaml=CONFIG + "  max_years_experience: 6\n"))
    assert run_fitcheck(engine, box, a, client=ai)["shown_again"] == 0 and ai.calls == 3


def test_fit_check_stops_at_the_daily_limit(env, monkeypatch):
    from jobhunter.multiuser import fitcheck
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    save_postings(engine, [job(n) for n in range(10, 15)], "germany")
    run_match(engine, a)
    monkeypatch.setattr(fitcheck, "DAILY", 2)
    ai = FakeAI()
    result = fitcheck.run_fitcheck(engine, box, a, client=ai)
    assert ai.calls == 2 and result["budget_left"] is False


def test_a_skipped_job_stays_skipped_after_a_profile_change(env):
    from jobhunter.multiuser.fitcheck import run_fitcheck
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    save_postings(engine, [job(1)], "germany")
    run_match(engine, a)
    ai = FakeAI()
    run_fitcheck(engine, box, a, client=ai)                      # Databricks missing: hidden
    with engine.begin() as conn:
        conn.execute(schema.profiles.update().values(profile_yaml=PROFILE + "  - Databricks\n"))
    ai.create = lambda **kw: FakeAI.create(FakeAI(), messages=[{"content": "Acme 2"}])
    assert run_fitcheck(engine, box, a, client=ai)["shown_again"] == 0            # checked once: stays skipped
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "skipped"


# ------------------------------------------------------------------ Germany and India in one account
def test_one_account_can_search_germany_and_india(env):
    from jobhunter.multiuser.collect import region_of_job, regions_of
    engine = env[0]
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(region="germany,india"))
    seen = {}

    def collect(settings, keep=None, session=None):
        region = settings.search["region"]
        seen[region] = True
        j = job(1 if region == "germany" else 2)
        j.location = "Berlin" if region == "germany" else "Hyderabad, Telangana"
        return [j]
    run_collect(engine, collect=collect)
    assert seen == {"germany": True, "india": True}                 # searched once in each country
    with engine.connect() as conn:
        regions = dict(conn.execute(select(schema.postings.c.uid, schema.postings.c.region)).all())
    assert sorted(regions.values()) == ["germany", "india"]
    run_match(engine, a)
    with engine.connect() as conn:
        mine = {r.posting_uid: r.status for r in conn.execute(select(schema.matches).where(schema.matches.c.user_id == a))}
    assert set(mine) == set(regions) and set(mine.values()) == {"new"}   # both countries in the list
    assert regions_of("germany,india") == ["germany", "india"] and regions_of("") == ["germany"]
    assert regions_of("mars") == ["germany"]
    li = job(3); li.location = "Bengaluru, Karnataka"
    assert region_of_job(li, ["germany", "india"]) == "india"
    li.location = "Munich"
    assert region_of_job(li, ["germany", "india"]) == "germany"


def test_my_jobs_filters_by_country_and_ad_language(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.connect() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
    with engine.begin() as conn:
        for u, reg, lang, title in (("a", "germany", "en", "Data Analyst"), ("b", "india", "en", "Data Engineer"),
                                    ("c", "germany", "de", "Datenanalyst")):
            conn.execute(schema.postings.insert().values(uid=u, title=title, company="X", location="Y", region=reg,
                                                         language=lang, url="https://e.com", closed=False))
            conn.execute(schema.matches.insert().values(user_id=uid, posting_uid=u, score=80, status="new"))
    def titles(q):
        text = c.get("/" + q).text
        return {t for t in ("Data Analyst", "Data Engineer", "Datenanalyst") if f">{t}</a>" in text}
    assert titles("") == {"Data Analyst", "Data Engineer", "Datenanalyst"}
    assert titles("?country=india") == {"Data Engineer"}
    assert titles("?lang=de") == {"Datenanalyst"}
    assert titles("?country=germany&lang=en") == {"Data Analyst"}
    assert titles("?country=mars") == {"Data Analyst", "Data Engineer", "Datenanalyst"}   # unknown = all
    assert "data-auto" in c.get("/").text and c.get("/app.js").status_code == 200


def test_ad_language_is_detected():
    from jobhunter.multiuser.collect import ad_language
    de = "Wir suchen eine engagierte Person für unser Team. Sie verfügen über sehr gute Kenntnisse in SQL und " * 5
    assert ad_language("Datenanalyst (m/w/d)", de) == "de"
    assert ad_language("Data Analyst", "We are looking for a data analyst with strong SQL and Python skills. " * 5) == "en"


def test_admin_update_button_asks_the_server_to_update(client, monkeypatch):
    c, engine, tmp = client
    sign_up(c, tmp, "boss@example.com")
    assert c.post("/admin/update").status_code == 403                 # normal users can't
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    (tmp / "keys" / "version.txt").write_text("abc1234\n")
    assert "abc1234" in c.get("/admin").text
    c.post("/admin/update")
    assert (tmp / "keys" / "update-request").is_file()
    assert "update requested" in c.get("/admin").text


def test_a_job_in_india_counts_as_india_whichever_search_found_it(env):
    engine = env[0]
    j = job(9); j.location = "Bangalore, India"
    save_postings(engine, [j], "germany")
    with engine.connect() as conn:
        assert conn.execute(select(schema.postings.c.region)).scalar() == "india"


# ------------------------------------------------------------------ Make CV + letter: your clicks always get through
def test_automatic_cvs_never_use_up_the_clicks(env, monkeypatch):
    from jobhunter.multiuser import tailoring
    engine = env[0]
    a = add_user(engine, "a@example.com")
    from jobhunter.multiuser.collect import use_budget
    assert use_budget(engine, a, kind="tailor-auto", limit=1) and not use_budget(engine, a, kind="tailor-auto", limit=1)
    assert use_budget(engine, a)                                    # the automatic one did not count here


def test_make_cv_click_says_what_happens(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.connect() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
    box = SecretBox()
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=uid, name="ai_key", value=box.seal("k" * 30), hint=""))
        conn.execute(schema.postings.insert().values(uid="p1", title="Data Analyst", company="X", location="Berlin",
                                                     region="germany", url="https://e.com", closed=False))
        conn.execute(schema.matches.insert().values(user_id=uid, posting_uid="p1", score=80, status="new"))
    r = c.post("/jobs/p1/prepare", follow_redirects=False)
    assert "msg=" in r.headers["location"]
    page_ = c.get(r.headers["location"]).text
    assert "ready in about a minute" in page_ and "Being made" in page_
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(daily_tailor_limit=1))
        conn.execute(schema.usage.insert().values(user_id=uid, day=date.today().isoformat(), kind="tailor", count=1))
    r = c.post("/jobs/p1/prepare", follow_redirects=False)
    assert "err=" in r.headers["location"] and "used up" in c.get(r.headers["location"]).text
    r = c.post("/account/cv-limit", data={"limit": "25"}, follow_redirects=False)
    with engine.connect() as conn:
        assert conn.execute(select(schema.users.c.daily_tailor_limit)).scalar() == 25
        assert all(t.run_after <= time.time() for t in conn.execute(select(schema.tasks).where(schema.tasks.c.kind == "tailor")))


def test_a_worker_can_be_a_fast_lane_for_cvs(env, monkeypatch):
    from jobhunter.multiuser.worker import Worker
    monkeypatch.setenv("MULTI_WORKER_KINDS", "tailor")
    engine, files, box, _ = env
    w = Worker(engine=engine, files=files, box=box)
    assert w.kinds == ["tailor"]
    with engine.begin() as conn:
        queue.enqueue(conn, "collect", {}, None)
    assert queue.claim(engine, "x", w.kinds) is None                 # never picks up the job search


@pytest.mark.skipif(not os.environ.get("MULTI_TEST_PG_URL"), reason="needs a PostgreSQL test database")
def test_every_page_works_with_the_restricted_database_login(env, monkeypatch, tmp_path):
    """The web app runs as jobhunter_app (row-level security), exactly as on the server."""
    import smtplib
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from jobhunter.multiuser.api import create_app
    engine, files, box, _ = env
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER ROLE jobhunter_app LOGIN PASSWORD 'apppw'")
    owner_url = os.environ["MULTI_TEST_PG_URL"]
    app_url = "postgresql+psycopg://jobhunter_app:apppw@" + owner_url.split("@", 1)[1]
    app_engine = create_engine(app_url)
    c = TestClient(create_app(engine=app_engine, files=files, box=box))
    c.headers["origin"] = "http://testserver"
    code = make_invite(engine)
    r = c.post("/signup", data={"email": "me@example.com", "password": "a long password 1", "invite": code},
               follow_redirects=False)
    assert r.status_code == 303
    c.get(verify_link(tmp_path), follow_redirects=False)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin", email_verified=True))
        uid = conn.execute(select(schema.users.c.id)).scalar()
    c.post("/login", data={"email": "me@example.com", "password": "a long password 1"})
    for path in ("/", "/?show=all&country=india&lang=de&age=24h&source=adzuna", "/account", "/admin", "/app.js", "/stats"):
        assert c.get(path).status_code == 200, path
    assert c.post("/account/key", data={"key": "sk-ant-" + "k" * 40}, follow_redirects=False).status_code == 303
    assert c.post("/account/region", data={"region": "germany,india"}, follow_redirects=False).status_code == 303
    save_postings(engine, [job(1)], "germany")
    with engine.begin() as conn:
        conn.execute(schema.matches.insert().values(user_id=uid, posting_uid=job(1).uid, score=80, status="new"))
        conn.execute(schema.usage.insert().values(user_id=uid, day=date.today().isoformat(), kind="tailor", count=10))
        conn.execute(schema.tasks.insert().values(kind="tailor", payload="{}", user_id=uid, status="queued",
                                                  priority=2, attempts=0, created_at=time.time(),
                                                  run_after=time.time() + 6 * 3600))
    r = c.post(f"/jobs/{job(1).uid}/prepare", follow_redirects=False)
    assert "err=" in r.headers["location"]                            # the limit message really shows
    c.post("/account/cv-limit", data={"limit": "20"})
    with engine.connect() as conn:                                     # and waiting CVs really start
        assert all(t.run_after <= time.time() for t in conn.execute(select(schema.tasks)
                                                                    .where(schema.tasks.c.kind == "tailor")))
    assert c.post(f"/jobs/{job(1).uid}/status", data={"status": "applied"}, follow_redirects=False).status_code == 303
    import re as _re                                                   # the MCP connector, restricted login too
    mcp_path = "/mcp/" + _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp").text).group(1)
    for name, args in (("list_jobs", {"status": "all"}), ("stats", {}), ("job_details", {"job_id": job(1).uid[:10]}),
                       ("set_status", {"job_id": job(1).uid[:10], "status": "interview"}),
                       ("add_application", {"company": "Zeta", "title": "BI Analyst"})):
        r = c.post(mcp_path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}}).json()["result"]
        assert not r["isError"], (name, r)

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): pass
        def send_message(self, msg): pass
    monkeypatch.setattr(smtplib, "SMTP_SSL", Smtp)
    assert c.post("/admin/mailbox", data={"address": "me@gmail.com", "password": "abcdabcdabcdabcd"},
                  follow_redirects=False).status_code == 303
    assert "Emailed to" in c.post("/admin/invites", data={"note": "Friend", "email": "f@example.com"}).text
    assert c.post("/admin/update", follow_redirects=False).status_code == 303


def test_up_to_three_gmail_inboxes_are_read(client, monkeypatch):
    import imaplib
    from jobhunter.multiuser.collect import read_mailboxes, active_users
    c, engine, tmp = client
    sign_up(c, tmp)

    class Imap:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): pass
    monkeypatch.setattr(imaplib, "IMAP4_SSL", Imap)
    for n, addr in enumerate(("login@gmail.com", "linkedin@gmail.com", "third@gmail.com", "fourth@gmail.com")):
        r = c.post("/account/mailbox", data={"address": addr, "password": "abcdabcdabcdabcd"}, follow_redirects=False)
        assert ("err=" in r.headers["location"]) == (n == 3)       # the 4th is refused
    page_ = c.get("/account").text
    assert "linkedin@gmail.com" in page_ and "third@gmail.com" in page_ and "Add another" not in page_
    c.post("/account/mailbox", data={"address": "linkedin@gmail.com", "password": "efghefghefghefgh"})  # update, no new slot
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(schema.secrets_table)
                            .where(schema.secrets_table.c.name.like("mailbox%"))).scalar() == 3
        people = active_users(conn)
    seen = []

    def fetch(cfg, address, password):
        seen.append((address, password))
        if address == "third@gmail.com":
            raise OSError("down")                                    # one broken inbox: the others still count
        j = job(len(seen)); j.location = "Berlin"
        return [j]
    import jobhunter.collectors as col
    monkeypatch.setattr(col, "fill_missing_descriptions", lambda *a, **k: None)
    out = read_mailboxes(engine, SecretBox(), people, fetch=fetch, session=object())
    assert sorted(a for a, _ in seen) == ["linkedin@gmail.com", "login@gmail.com", "third@gmail.com"]
    assert ("linkedin@gmail.com", "efghefghefghefgh") in seen and list(out.values()) == [2]
    c.post("/account/mailbox/delete", data={"slot": "mailbox2"})
    assert "linkedin@gmail.com" not in c.get("/account").text
    assert c.post("/account/mailbox/delete", data={"slot": "ai_key"}).status_code == 400   # only mailboxes


def test_cv_photo_upload_is_used_in_server_cvs(client, env, monkeypatch):
    import io
    from types import SimpleNamespace
    from PIL import Image
    from jobhunter.documents import photo_path
    from jobhunter.multiuser.tailoring import run_tailor
    import jobhunter.humanize as hz
    c, engine, tmp = client
    files, box = env[1], env[2]
    sign_up(c, tmp)
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(
            user_id=uid, config_yaml=CONFIG,
            profile_yaml=PROFILE.replace("personal:", "personal:\n  photo: photo.jpg", 1)))   # laptop leftover
        conn.execute(schema.secrets_table.insert().values(user_id=uid, name="ai_key", value=box.seal("k" * 30), hint=""))
    assert "No photo yet" in c.get("/account").text
    assert "not a photo" in c.post("/account/photo", files={"photo": ("x.jpg", b"hello", "image/jpeg")}).text

    buf = io.BytesIO()
    Image.new("RGB", (600, 800), "gray").save(buf, "JPEG")
    assert "Photo saved" in c.post("/account/photo", files={"photo": ("me.jpg", buf.getvalue(), "image/jpeg")}).text
    assert 'src="/account/photo"' in c.get("/account").text
    assert c.get("/account/photo").headers["content-type"] == "image/jpeg"

    save_postings(engine, [job(1), job(2)], "germany")
    run_match(engine, uid)
    used = []

    def docs(profile, t, job_, out, make_pdf=True):
        found = photo_path(profile)
        used.append(found and found.read_bytes()[:2])
        (out / "cv.pdf").write_bytes(b"%PDF cv")
        return {"cv_pdf": str(out / "cv.pdf")}
    monkeypatch.setattr(hz, "humanize_paragraphs", lambda p, *a, **k: p)
    fake = lambda *a, **k: SimpleNamespace(letter_paragraphs=["Hi"], engine="fake")
    run_tailor(engine, files, box, uid, job(1).uid, tailor_fn=fake, documents_fn=docs)
    assert used[0] == b"\xff\xd8"     # the uploaded photo, as JPEG

    c.post("/account/photo/delete")
    assert "No photo yet" in c.get("/account").text
    run_tailor(engine, files, box, uid, job(2).uid, tailor_fn=fake, documents_fn=docs)
    assert used[1] is None                     # no photo: the laptop file name is ignored, CV made without one


def test_a_stuck_task_is_given_back_and_the_worker_restarts(env, monkeypatch):
    import threading
    import jobhunter.multiuser.worker as wk
    from jobhunter.multiuser import queue as q
    engine, files, box, _ = env
    monkeypatch.setitem(wk.LIMITS, "collect", 0)          # any running collect counts as stuck
    release = threading.Event()
    w = wk.Worker(engine=engine, files=files, box=box, name="w1",
                  handlers={"collect": lambda t: release.wait(5)})
    with engine.begin() as conn:
        q.enqueue(conn, "collect", {"slot": 1}, None, max_attempts=2)
    runner = threading.Thread(target=w.run_one)
    runner.start()
    exits = []
    for _ in range(100):
        if w.current:
            break
        time.sleep(0.02)
    w.stopping = False

    def fake_exit(code):
        exits.append(code)
        w.stopping = True
    w.watchdog(check_every=0.01, exit=fake_exit)
    history = q.history(engine)                            # (a real worker is gone now; this one is released)
    release.set(); runner.join()
    assert exits == [70]
    assert history[0]["status"] == "queued" and "stuck" in history[0]["error"]


def test_admin_shows_the_last_job_searches(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    from jobhunter.multiuser import queue as q
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
        q.enqueue(conn, "collect", {"slot": 7}, None)
    page_ = c.get("/admin").text
    assert "Last job searches" in page_ and "job search" in page_


def test_a_working_task_keeps_its_heartbeat(env):
    import jobhunter.multiuser.worker as wk
    engine, files, box, _ = env
    with engine.begin() as conn:
        queue.enqueue(conn, "collect", {}, None)
    w = wk.Worker(engine=engine, files=files, box=box, name="w1")
    task = queue.claim(engine, "w1")
    w.current = (task, time.monotonic())
    with engine.begin() as conn:
        conn.execute(schema.tasks.update().values(locked_at=time.time() - 3600))
    w.heartbeat()
    assert queue.requeue_stale(engine) == 0          # still alive: a 90-minute search is not taken over


def test_search_history_shows_the_real_start_despite_heartbeats(env):
    import jobhunter.multiuser.worker as wk
    engine, files, box, _ = env
    with engine.begin() as conn:
        queue.enqueue(conn, "collect", {}, None)
    task = queue.claim(engine, "w1")
    with engine.begin() as conn:
        conn.execute(schema.tasks.update().values(started_at=time.time() - 1800))
    w = wk.Worker(engine=engine, files=files, box=box, name="w1")
    w.current = (task, time.monotonic())
    w.heartbeat()
    queue.done(engine, task["id"], wk.search_note({"took": {"germany": 900, "india": 10}, "new": 4}))
    row = queue.history(engine)[0]
    assert row["finished_at"] - row["locked_at"] > 1700
    assert row["error"] == "germany 15 min · india <1 min · 4 new jobs"


def test_import_applications_from_excel_and_csv(client, env):
    import io
    from openpyxl import Workbook
    from jobhunter.multiuser.worker import Worker
    from jobhunter.multiuser.importer import read_rows, status_of, date_of
    c, engine, tmp = client
    sign_up(c, tmp)
    other = add_user(engine, "friend@example.com")
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    j1, j2 = job(1), job(2)
    save_postings(engine, [j1, j2], "germany")
    run_match(engine, uid)
    c.post(f"/jobs/{j2.uid}/status", data={"status": "interview"})

    wb = Workbook(); ws = wb.active
    ws.append(["Applications by Muse"])                                   # a title row above the header
    ws.append(["Company", "Position", "Job link", "Application status", "Date applied", "City"])
    ws.append(["ACME 1 GmbH", "data engineer", "", "Submitted", "10.12.2026", "Berlin"])    # in the list
    ws.append(["Acme 2", "Senior Data Engineer (m/w/d)", "", "applied", "2026-12-10", "Berlin"])               # interview stays
    ws.append(["Zeta AG", "Junior Data Analyst", "https://zeta.example/jobs/9?utm_source=x", "Rejected", "", "Munich"])
    buf = io.BytesIO(); wb.save(buf)
    r = c.post("/import", files={"file": ("muse.xlsx", buf.getvalue(), "application/octet-stream")})
    assert "3 applications read" in r.text and "1 jobs in your list updated" in r.text
    assert "1 jobs Job Hunter had not seen" in r.text and "1 kept their later status" in r.text
    Worker(engine=engine, files=env[1], box=env[2], name="w").run_one()        # adds Zeta
    with engine.connect() as conn:
        got = dict(conn.execute(select(schema.postings.c.company, schema.matches.c.status)
                                .join(schema.matches, schema.matches.c.posting_uid == schema.postings.c.uid)
                                .where(schema.matches.c.user_id == uid)).all())
        applied_on = conn.execute(select(schema.matches.c.applied_at).where(schema.matches.c.posting_uid == j1.uid)).scalar()
    assert got == {"Acme 1": "applied", "Acme 2": "interview", "Zeta AG": "rejected"}
    assert applied_on == "2026-12-10"
    assert "Zeta AG" in c.get("/?show=rejected").text
    run_match(engine, other)                                    # one person's applications never reach others
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(schema.matches)
                            .where(schema.matches.c.user_id == other)).scalar() == 2

    # the same Zeta job again (other link form, CSV with semicolons): no duplicate
    csv_ = "Firma;Stelle;Link;Status\nZeta AG;Junior Data Analyst;https://www.zeta.example/jobs/9/;Interview\n"
    r = c.post("/import", files={"file": ("list.csv", csv_.encode("cp1252"), "text/csv")})
    assert "1 kept their later status" in r.text and "being added" not in r.text   # found; rejected stays rejected
    assert "Bitte" not in c.post("/import", files={"file": ("x.pdf", b"%PDF", "application/pdf")}).text
    assert "Excel file (.xlsx) or a CSV" in c.post("/import", files={"file": ("x.pdf", b"%PDF", "application/pdf")}).text
    assert "column found" in c.post("/import", files={"file": ("a.csv", b"foo,bar\n1,2\n", "text/csv")}).text
    assert c.get("/import/template.csv").text.startswith("Company,Job title")
    assert status_of("Absage erhalten") == "rejected" and status_of("") == "applied"
    assert date_of("12/10/2026") in ("2026-10-12", "2026-12-10")
    assert read_rows("a.csv", b"Company,Link\nX,https://www.linkedin.com/jobs/view/data-1234567/\n")[0]["company"] == "X"


def test_scoring_keeps_the_stored_job_id_and_old_entries_are_reconnected(env):
    from jobhunter.multiuser.collect import job_from_posting
    from jobhunter.multiuser.schema import _m15_reconnect_orphans
    engine = env[0]
    a = add_user(engine, "a@example.com")
    odd = job(1)
    odd.external_id = None                                  # stored as NULL, read back as ""
    save_postings(engine, [odd], "germany")
    with engine.connect() as conn:
        stored = conn.execute(select(schema.postings.c.uid)).scalar()
        row = dict(conn.execute(select(schema.postings)).mappings().first())
    assert job_from_posting({**row, "uid": None}).uid != stored        # the old bug: a different ID
    run_match(engine, a)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.posting_uid)).scalar() == stored
    # an entry saved by the old code is reconnected by the migration
    with engine.begin() as conn:
        conn.execute(schema.matches.update().values(posting_uid=job_from_posting({**row, "uid": None}).uid))
        _m15_reconnect_orphans(conn)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.posting_uid)).scalar() == stored


def test_health_warnings_are_emailed_once_then_all_clear(env, monkeypatch):
    from jobhunter.multiuser import health
    engine = env[0]
    a = add_user(engine, "boss@example.com")
    add_user(engine, "friend@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(role="admin"))
        queue.enqueue(conn, "collect", {}, None)
        conn.execute(schema.tasks.update().values(status="done", created_at=time.time() - 5 * 3600,
                                                  finished_at=time.time() - 3 * 3600))
        for i in range(3):
            queue.enqueue(conn, "tailor", {"posting": str(i)}, a)
        conn.execute(schema.tasks.update().where(schema.tasks.c.kind == "tailor").values(
            status="failed", finished_at=time.time(), error="APIError: key invalid"))
    sent = []
    send = lambda to, subject, body: sent.append((to, subject, body)) or True       # noqa: E731
    health.check(engine, send)
    assert [s[0] for s in sent] == ["boss@example.com"]                # admins only, never the friend
    assert "No job search has finished for 3.0 hours" in sent[0][2] and "key invalid" in sent[0][2]
    health.check(engine, send)
    assert len(sent) == 1                                              # not again for 12 hours
    with engine.begin() as conn:                                       # fixed: searches run, failures old
        conn.execute(schema.tasks.update().where(schema.tasks.c.kind == "collect").values(finished_at=time.time()))
        conn.execute(schema.tasks.update().where(schema.tasks.c.kind == "tailor").values(finished_at=time.time() - 2 * 86400))
    health.check(engine, send)
    assert sent[-1][1] == "Job Hunter: all good again" and len(sent) == 2
    health.check(engine, send)
    assert len(sent) == 2                                              # quiet while all is well


def test_every_job_card_has_a_date(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    dated, undated = job(1), job(2)
    dated.posted_at, undated.posted_at = "2026-12-09T10:00:00", ""
    save_postings(engine, [dated, undated], "germany")
    run_match(engine, uid)
    page_ = c.get("/").text
    assert "Posted " in page_ and "2026-12-09" in page_
    assert "Found just now" in page_ and "chip fresh" in page_          # under 24 hours: highlighted


def test_expired_button_and_short_limit_for_jobs_that_cannot_be_checked(client, env):
    from jobhunter.multiuser.worker import Worker
    from jobhunter.multiuser.expiry import close_expired
    c, engine, tmp = client
    sign_up(c, tmp)
    friend = add_user(engine, "friend@example.com")
    with engine.begin() as conn:
        me = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=me, profile_yaml=PROFILE, config_yaml=CONFIG))
    gone, fresh, old_ej, old_other = job(1), job(2), job(3), job(4)
    old_ej.source = "englishjobs"
    old_ej.posted_at = old_other.posted_at = time.strftime("%Y-%m-%d", time.localtime(time.time() - 20 * 86400))
    save_postings(engine, [gone, fresh, old_ej, old_other], "germany")
    run_match(engine, me); run_match(engine, friend)
    assert "✕ Expired" in c.get("/").text
    c.post(f"/jobs/{gone.uid}/expired")
    assert gone.title not in c.get("/").text or c.get("/").text.count(gone.uid) == 0
    Worker(engine=engine, files=env[1], box=env[2], name="w").run_one()        # closes it for everybody
    with engine.connect() as conn:
        st = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)
                               .where(schema.matches.c.user_id == friend)).all())
    assert st[gone.uid] == "skipped" and st[fresh.uid] == "new"
    close_expired(engine, checks=0)                    # englishjobs: 14 days; others keep the normal limit
    with engine.connect() as conn:
        st = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)
                               .where(schema.matches.c.user_id == friend)).all())
    assert st[old_ej.uid] == "skipped" and st[old_other.uid] == "new"


def test_same_job_from_several_sites_is_kept_once_with_the_official_link(env):
    from jobhunter.multiuser.collect import MERGED
    engine = env[0]
    a = add_user(engine, "a@example.com")
    board = job(1, title="Data Engineer (m/f/d)")
    board.company, board.location, board.source, board.url = "Acme GmbH", "Berlin, Germany", "englishjobs", "https://englishjobs.de/clickout/1"
    official = job(2, title="Data Engineer (all genders)")
    official.company, official.location, official.source = "ACME", "Berlin", "greenhouse"
    official.url, official.posted_at = "https://boards.greenhouse.io/acme/jobs/9", "2026-12-08"
    before = MERGED[0]
    save_postings(engine, [board], "germany")
    save_postings(engine, [official], "germany")
    with engine.connect() as conn:
        rows = conn.execute(select(schema.postings)).mappings().all()
    assert len(rows) == 1 and MERGED[0] == before + 1
    assert rows[0]["url"].startswith("https://boards.greenhouse.io") and rows[0]["sources"] == "englishjobs,greenhouse"
    assert rows[0]["posted_at"] == "2026-12-08"
    run_match(engine, a)
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(schema.matches)).scalar() == 1


def test_job_list_filters_by_age_and_source_newest_first(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    old, new = job(1), job(2)
    old.posted_at = time.strftime("%Y-%m-%d", time.localtime(time.time() - 6 * 86400))
    new.posted_at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 3 * 3600))
    new.source = "berlinstartupjobs"
    save_postings(engine, [old, new], "germany")
    run_match(engine, uid)
    page_ = c.get("/").text
    assert page_.index(new.uid) < page_.index(old.uid)                  # newest first
    assert "Posted 3h ago" in page_ and "Berlin Startup Jobs" in page_
    assert old.uid not in c.get("/?age=24h").text and new.uid in c.get("/?age=24h").text
    assert old.uid in c.get("/?age=7d").text
    only = c.get("/?source=berlinstartupjobs").text
    assert new.uid in only and old.uid not in only


def test_admin_shows_jobs_per_source(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    j = job(1)
    j.source = "berlinstartupjobs"
    save_postings(engine, [j], "germany")
    page_ = c.get("/admin").text
    assert "Sources" in page_ and "Berlin Startup Jobs" in page_ and "Job feeds" in page_


def test_old_duplicates_are_merged_once(env):
    from jobhunter.multiuser.schema import _m17_merge_old_duplicates
    engine = env[0]
    a = add_user(engine, "a@example.com")
    x, y = job(1), job(2)
    x.source, y.source = "databerlin", "arbeitsagentur"
    save_postings(engine, [x], "germany")
    with engine.begin() as conn:                    # saved by the old code: no key, so not merged then
        conn.execute(schema.postings.update().values(dedupe_key=None))
    save_postings(engine, [y], "germany")
    with engine.begin() as conn:
        conn.execute(schema.postings.update().values(dedupe_key="acme|data engineer|berlin"))
    run_match(engine, a)
    with engine.begin() as conn:
        _m17_merge_old_duplicates(conn)
    with engine.connect() as conn:
        rows = {r.uid: r for r in conn.execute(select(schema.postings)).all()}
        st = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)).all())
    assert not rows[x.uid].closed and rows[y.uid].closed and rows[x.uid].sources == "databerlin,arbeitsagentur"
    assert st.get(y.uid, "skipped") == "skipped"


def test_listing_site_dates_are_not_called_posted():
    from jobhunter.multiuser.api import posted_label
    label, fresh, exact = posted_label(time.strftime("%Y-%m-%d"), time.time(), "englishjobs")
    assert label.startswith("Listed on englishjobs.de today") and not fresh and not exact
    label, fresh, _ = posted_label(time.strftime("%Y-%m-%d"), time.time(), "greenhouse")
    assert label.startswith("Posted today") and fresh


def test_admin_saves_job_api_keys_encrypted_and_search_uses_them(client, env):
    from jobhunter.multiuser.collect import service_api_keys
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    assert "Job search API keys" in c.get("/admin").text
    r = c.post("/admin/apikeys", data={"adzuna_id": "abc123", "adzuna_key": "k" * 32, "jooble": ""})
    assert "Keys saved" in r.text and "✅ saved" in r.text
    with engine.connect() as conn:
        raw = conn.execute(select(schema.service_settings.c.value).where(schema.service_settings.c.name == "apikeys")).scalar()
    assert "abc123" not in raw                                          # encrypted
    assert service_api_keys(engine, env[2]) == {"adzuna_id": "abc123", "adzuna_key": "k" * 32}
    c.post("/admin/apikeys", data={"adzuna_id": "remove", "adzuna_key": "remove"})
    assert service_api_keys(engine, env[2]) == {}
    assert "does not look right" in c.post("/admin/apikeys", data={"jooble": "bad key!"}).text


def test_search_words_are_taken_from_every_user_in_turn():
    from jobhunter.config import Settings
    from jobhunter.multiuser.collect import merged_settings
    s1 = Settings(config={"sources": {"arbeitsagentur": {"enabled": True, "queries": ["A1", "A2", "A3"]}}}, profile={})
    s2 = Settings(config={"sources": {"arbeitsagentur": {"enabled": True, "queries": ["B1", "a1", "B2"]}}}, profile={})
    merged = merged_settings([s1, s2], "germany")
    assert merged.sources["arbeitsagentur"]["queries"] == ["A1", "B1", "A2", "A3", "B2"]   # in turn, no repeats


def test_stats_page_shows_collection_and_my_numbers(client):
    from jobhunter.multiuser.stats import reason_group
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
        queue.enqueue(conn, "collect", {}, None)
        conn.execute(schema.tasks.update().values(status="done", started_at=time.time() - 1600,
                                                  finished_at=time.time() - 60, error="germany 11 min · 7 new jobs"))
    a, b = job(1), job(2)
    b.source = "adzuna"
    save_postings(engine, [a, b], "germany")
    run_match(engine, uid)
    c.post(f"/jobs/{a.uid}/status", data={"status": "applied"})
    page_ = c.get("/stats").text
    assert "Your jobs per day" in page_ and "Adzuna" in page_ and "<svg" in page_
    assert ">7<" in page_                                             # the round's new jobs as a bar
    assert "Applications per day" in page_ and 'href="/stats"' in page_
    assert reason_group("asks for 3+ years experience") == "Asks for more experience"
    assert c.get("/stats", follow_redirects=False).status_code == 200


def test_alert_emails_are_split_by_site_on_stats(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))          # the whole-server part
    a, b = job(1), job(2)
    a.source = b.source = "email"
    a.url, b.url = "https://www.linkedin.com/jobs/view/123/", "https://www.stepstone.de/stellenangebote--x-123-inline.html"
    save_postings(engine, [a, b], "germany")
    page_ = c.get("/stats").text
    assert "LinkedIn (alert email)" in page_ and "StepStone (alert email)" in page_


def test_alert_jobs_are_named_by_the_site_that_emailed_them(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    a = job(1)
    a.source, a.url = "email", "https://click.mailer.example/abc"           # a tracking link: no site name in it
    a.extra["via"] = "absolventa"
    save_postings(engine, [a], "germany")
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    run_match(engine, uid)
    page_ = c.get("/stats").text
    assert "Absolventa (alert email)" in page_ and "Whole server" not in page_     # own jobs; server part: admin only



def test_each_person_sees_their_own_stats(client, env):
    c, engine, tmp = client
    sign_up(c, tmp)
    other = add_user(engine, "friend@example.com")
    with engine.begin() as conn:
        me = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=me, profile_yaml=PROFILE, config_yaml=CONFIG))
    j = job(1)
    j.source = "berlinstartupjobs"
    save_postings(engine, [j], "germany")
    run_match(engine, other)                                   # only the friend's list has it
    page_ = c.get("/stats").text
    assert "Berlin Startup Jobs" not in page_ and "Jobs that reached your list" in page_


def test_admin_can_retry_failed_tasks(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
        queue.enqueue(conn, "fitcheck", {}, None)
        conn.execute(schema.tasks.update().values(status="failed", error="KeyError: 'bullets'"))
    assert "Retry failed tasks" in c.get("/admin").text
    assert queue.retry_failed_if_asked(engine) == 0                     # nobody asked
    assert "run again" in c.post("/admin/retry-failed").text
    assert queue.retry_failed_if_asked(engine) == 1
    with engine.connect() as conn:
        assert conn.execute(select(schema.tasks.c.status)).scalar() == "queued"
    assert queue.retry_failed_if_asked(engine) == 0                     # once per press


def test_jobs_hidden_for_a_short_ad_come_back_marked_not_checked(client):
    from jobhunter.multiuser.schema import _m19_unhide_short_ads
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        uid = conn.execute(select(schema.users.c.id)).scalar()
        conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE, config_yaml=CONFIG))
    short = job(1)
    short.description = "Data Engineer, Berlin."                        # an alert-email snippet
    save_postings(engine, [short], "germany")
    run_match(engine, uid)
    with engine.begin() as conn:                                         # hidden by the old rule
        conn.execute(schema.matches.update().values(status="skipped",
                                                    excluded_reason="no ad text to check skills and experience"))
        _m19_unhide_short_ads(conn)
    run_match(engine, uid)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "new"
    assert "Not checked – open the ad" in c.get("/").text


def test_open_jobs_with_only_a_snippet_get_their_full_ad_read(env, monkeypatch):
    import jobhunter.collectors as col
    from jobhunter.multiuser.collect import fill_open_ad_texts
    engine = env[0]
    a = add_user(engine, "a@example.com")
    wd, jb = job(1), job(2)
    wd.source, wd.url, wd.description = "workday", "https://airbus.wd3.myworkdayjobs.com/Airbus/job/Hamburg/DA_JR1", ""
    jb.source, jb.url, jb.description = "jooble", "https://jooble.org/desc/5", ""
    save_postings(engine, [wd, jb], "germany")
    run_match(engine, a)
    asked = []
    monkeypatch.setattr(col, "workday_description", lambda s, url: asked.append(url) or "SQL dbt Python " * 30)
    monkeypatch.setattr(col, "description_for", lambda s, url: asked.append(url) or "x" * 300)
    assert fill_open_ad_texts(engine, object()) == 1
    assert asked == [wd.url]                                          # Jooble's pages are never opened
    with engine.connect() as conn:
        texts = dict(conn.execute(select(schema.postings.c.uid, schema.postings.c.description)).all())
    assert texts[wd.uid].startswith("SQL dbt") and not texts[jb.uid]


def test_mcp_connector_works_on_my_list_only(client, env):
    import re as _re
    c, engine, tmp = client
    sign_up(c, tmp)
    friend = add_user(engine, "friend@example.com")
    with engine.begin() as conn:
        me = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=me, profile_yaml=PROFILE, config_yaml=CONFIG))
    mine, theirs = job(1), job(2, title="Data Engineer Secret")
    mine.description = "We use SQL, Python and dbt every day. " * 10
    save_postings(engine, [mine], "germany")
    run_match(engine, me)
    save_postings(engine, [theirs], "germany")
    run_match(engine, friend)

    assert "No connector yet" in c.get("/account").text
    page_ = c.post("/account/mcp").text
    url = _re.search(r"<code[^>]*>([^<]*/mcp/[\w-]+)</code>", page_).group(1)
    path = "/mcp/" + url.rsplit("/mcp/", 1)[1]
    assert "✅ <b>Claude</b>" in c.get("/account").text

    def rpc(method, params=None, i=1):
        return c.post(path, json={"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}).json()

    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
    assert init["result"]["serverInfo"]["name"] == "job-hunter" and "tools" in init["result"]["capabilities"]
    assert c.post(path, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    names = {t["name"] for t in rpc("tools/list")["result"]["tools"]}
    assert names == {"list_jobs", "search_jobs", "job_details", "set_status", "make_cv", "cv_files", "form_answers", "save_form_answer",
                     "list_documents", "save_ad_text", "add_application", "stats",
                     "leave_note", "answer_note", "read_notes"}

    def tool(name, **args):
        r = rpc("tools/call", {"name": name, "arguments": args})["result"]
        return r["content"][0]["text"], r["isError"]

    text, err = tool("list_jobs")
    assert not err and mine.uid[:10] in text and "Secret" not in text          # never the friend's jobs
    assert "Secret" not in tool("search_jobs", query="secret", status="all")[0]
    details, _ = tool("job_details", job_id=mine.uid[:10])
    assert "SQL, Python and dbt" in details and "make_cv" in details
    assert tool("job_details", job_id=theirs.uid[:10])[1]                       # not yours: an error
    assert "No AI key" in tool("make_cv", job_id=mine.uid[:10])[0]              # an open job, but no key saved
    assert "now 'applied'" in tool("set_status", job_id=mine.uid[:10], status="applied")[0]
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status).where(schema.matches.c.user_id == me)).scalar() == "applied"
    assert "No CV was made" in tool("make_cv", job_id=mine.uid[:10])[0]         # sent applications keep their CV
    assert "No CV yet" in tool("cv_files", job_id=mine.uid[:10])[0]
    assert "being added" in tool("add_application", company="Zeta AG", title="BI Analyst", link="https://zeta.example/9")[0]
    assert "applied: 1" in tool("stats")[0]
    assert rpc("nope")["error"]["code"] == -32601
    assert c.post("/mcp/" + "x" * 40, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404
    c.post("/account/mcp/delete")
    assert c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404   # revoked


def test_mcp_is_reachable_from_claudes_servers_without_an_origin_header(client):
    import re as _re
    from fastapi.testclient import TestClient
    c, engine, tmp = client
    sign_up(c, tmp)
    path = "/mcp/" + _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp").text).group(1)
    bare = TestClient(c.app)                       # like Claude's servers: no cookie, no Origin, no Referer
    r = bare.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2025-06-18", "capabilities": {}}})
    assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "job-hunter"
    assert bare.post("/account/mcp").status_code == 403           # everything else still needs Job Hunter's page


def test_muse_gets_its_own_address_and_downloads_the_tailored_cv(client):
    import re as _re
    from fastapi.testclient import TestClient
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.connect() as conn:
        me = conn.execute(select(schema.users.c.id)).scalar()
    claude = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Claude"}).text).group(1)
    muse = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Muse"}).text).group(1)
    account = c.get("/account").text
    assert "<b>Claude</b>" in account and "<b>Muse</b>" in account
    bare = TestClient(c.app)                                   # Muse's computer: no cookie, no Origin
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert bare.post(f"/mcp/{claude}", json=ping).status_code == 200      # both work side by side
    assert bare.post(f"/mcp/{muse}", json=ping).status_code == 200
    with engine.begin() as conn:
        conn.execute(schema.postings.insert().values(uid="pjob123456", title="Data Analyst", company="X",
                                                     location="Berlin", region="germany", url="https://x.example/apply",
                                                     closed=False, description="ad " * 100))
        conn.execute(schema.matches.insert().values(user_id=me, posting_uid="pjob123456", score=80, status="prepared",
                                                    cv_key=f"users/{me}/docs/pjob123456/CV_X.pdf",
                                                    letter_key=f"users/{me}/docs/pjob123456/Letter_X.pdf"))
    store = _api_files(c)
    store.put(f"users/{me}/docs/pjob123456/CV_X.pdf", b"%PDF cv")
    store.put(f"users/{me}/docs/pjob123456/Letter_X.pdf", b"%PDF letter")
    r = bare.post(f"/mcp/{muse}", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                        "params": {"name": "cv_files", "arguments": {"job_id": "pjob123456"}}}).json()
    text = r["result"]["content"][0]["text"]
    link = _re.search(r"CV \(PDF\): \S+(/mcp/[\w-]+/file/pjob123456/cv)", text).group(1)
    assert "https://x.example/apply" in text
    got = bare.get(link)
    assert got.status_code == 200 and got.content == b"%PDF cv" and got.headers["content-type"] == "application/pdf"
    assert bare.get(f"/mcp/{'x' * 40}/file/pjob123456/cv").status_code == 404     # a wrong address gets nothing
    head = {"Authorization": f"Bearer {muse}"}                    # Muse's way: the secret in a header
    r = bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                              "params": {"name": "cv_files", "arguments": {"job_id": "pjob123456"}}}).json()
    text = r["result"]["content"][0]["text"]
    assert muse not in text                                       # no secret inside the links
    hlink = _re.search(r"CV \(PDF\): \S+(/mcp/file/pjob123456/cv)", text).group(1)
    assert bare.get(hlink).status_code == 404                     # without the header: nothing
    got = bare.get(hlink, headers=head)
    assert got.status_code == 200 and got.content == b"%PDF cv"
    lst = bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                                "params": {"name": "list_jobs", "arguments": {"status": "prepared"}}}).json()
    assert "pjob123456" in lst["result"]["content"][0]["text"]
    hint = muse[:6]
    c.post("/account/mcp/delete", data={"hint": hint})                         # remove only Muse's
    assert bare.post(f"/mcp/{muse}", json=ping).status_code == 404
    assert bare.post(f"/mcp/{claude}", json=ping).status_code == 200
    assert bare.get(link).status_code == 404


def _api_files(c):
    """The file store the test app was made with."""
    for route in c.app.routes:
        if getattr(route, "path", "") == "/mcp/{token}/file/{job_id}/{kind}":
            return route.endpoint.__closure__ and next(
                cell.cell_contents for cell in route.endpoint.__closure__
                if hasattr(cell.cell_contents, "put") and hasattr(cell.cell_contents, "get"))
    raise AssertionError("no file route")


def test_every_open_job_with_a_full_ad_gets_a_cv_newest_first_up_to_my_number(env):
    from jobhunter.multiuser.tailoring import queue_auto_cvs
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(auto_cvs=3))
        for i, (desc, status, cv, age) in enumerate([
                ("full ad " * 50, "new", "", 5),          # old
                ("full ad " * 50, "new", "", 1),          # newest
                ("short", "new", "", 0),                  # only a snippet: gets one too (newest)
                ("full ad " * 50, "new", "x.pdf", 0),     # already has a CV
                ("full ad " * 50, "skipped", "", 0),      # hidden
                ("full ad " * 50, "new", "", 3),          # middle
                ("full ad " * 50, "new", "", 4)]):        # fourth: over today's number
            uid = f"p{i}"
            conn.execute(schema.postings.insert().values(uid=uid, title="Data Analyst", company=f"C{i}", location="Berlin",
                                                         region="germany", url="https://e.com", closed=False,
                                                         description=desc, collected_at=time.time() - age * 86400))
            conn.execute(schema.matches.insert().values(user_id=a, posting_uid=uid, score=70, status=status, cv_key=cv))
            conn.execute(schema.ai_checks.insert().values(user_id=a, posting_uid=uid, at=time.time(), key="k", result="{}"))
    assert queue_auto_cvs(engine, a) == 3
    with engine.connect() as conn:
        order = [json.loads(t.payload)["posting"] for t in conn.execute(
            select(schema.tasks).where(schema.tasks.c.kind == "tailor").order_by(schema.tasks.c.id))]
    assert order == ["p2", "p1", "p5"]                         # newest first (the snippet job too), one after the other
    assert queue_auto_cvs(engine, a) == 0                        # already waiting: nothing twice
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(auto_cvs=0))
        conn.execute(schema.tasks.delete())
    assert queue_auto_cvs(engine, a) == 0                        # 0 = off


def test_connector_accepts_the_secret_however_an_assistant_sends_it(client):
    import re as _re
    from urllib.parse import quote
    from fastapi.testclient import TestClient
    c, engine, tmp = client
    sign_up(c, tmp)
    secret = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Muse"}).text).group(1)
    bare = TestClient(c.app)
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    for url, headers in [(f"/mcp/{secret}", {}), (f"/mcp/{secret}/", {}), (f"/mcp/{quote(' ' + secret + ' ')}", {}),
                         ("/mcp", {"Authorization": f"Bearer {secret}"}), ("/mcp", {"X-Api-Key": secret}),
                         (f"/mcp?key={secret}", {})]:
        r = bare.post(url, json=ping, headers=headers, follow_redirects=False)
        assert r.status_code == 200, (url, headers, r.status_code, r.text)
    bad = secret[:-3] + "xyz"
    assert bare.post(f"/mcp/{bad}", json=ping, headers={"User-Agent": "MuseBot"}).status_code == 404
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    admin = c.get("/admin").text
    assert "Refused connector calls" in admin and "MuseBot" in admin
    assert bad not in admin and secret not in admin                     # never the secret itself


def test_locations_keep_only_the_place(env):
    from jobhunter.multiuser.schema import _m22_clean_locations
    engine, _, _, _ = env
    with engine.begin() as conn:
        conn.execute(schema.postings.insert().values(uid="dinjob", title="Data Analyst", company="DIN", region="germany",
                                                     location='Berlin (<ul style="list-style-type:circle;"> <li>In der Rolle a',
                                                     url="https://e.com", closed=False))
        conn.execute(schema.postings.insert().values(uid="okjob", title="Data Analyst", company="X", region="germany",
                                                     location="Weil am Rhein, Lörrach (Kreis)", url="https://e.com", closed=False))
        _m22_clean_locations(conn)
        got = dict(conn.execute(select(schema.postings.c.uid, schema.postings.c.location)).all())
    assert got == {"dinjob": "Berlin", "okjob": "Weil am Rhein, Lörrach (Kreis)"}
    assert Job(source="x", external_id="1", company="c", title="t", url="u", location="Hamburg (<p>x").location == "Hamburg"


def test_my_documents_for_muse(client):
    import re as _re
    from fastapi.testclient import TestClient
    c, engine, tmp = client
    sign_up(c, tmp)
    r = c.post("/account/documents", data={"kind": "degree", "label": "B.Tech degree certificate"},
               files={"doc": ("B.tech OD (final) Prüfung.pdf", b"%PDF-1.4 degree", "application/pdf")},
               follow_redirects=False)
    assert r.status_code == 303 and "Saved" in r.headers["location"]
    bad = c.post("/account/documents", data={"kind": "payslip"},
                 files={"doc": ("payslip.pdf", b"MZ not a pdf", "application/pdf")}, follow_redirects=False)
    assert "err=" in bad.headers["location"]                        # a fake PDF is refused
    c.post("/account/documents", data={"kind": "contract", "label": ""},
           files={"doc": ("Vertrag.doc", b"\xd0\xcf\x11\xe0 word", "application/msword")})
    page = c.get("/account").text
    assert "B.Tech degree certificate" in page and "Work contract" in page
    doc_id = _re.search(r'/account/documents/([0-9a-f]{10})"', page).group(1)
    assert c.get(f"/account/documents/{doc_id}").status_code == 200
    muse = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Muse"}).text).group(1)
    bare = TestClient(c.app)
    head = {"Authorization": f"Bearer {muse}"}
    out = bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "list_documents", "arguments": {}}}).json()
    text = out["result"]["content"][0]["text"]
    assert "2 document(s)" in text and muse not in text
    links = _re.findall(r"(/mcp/docs/[0-9a-f]{10})", text)
    assert len(links) == 2
    got = [bare.get(l, headers=head) for l in links]
    assert all(g.status_code == 200 for g in got) and {g.content[:4] for g in got} == {b"%PDF", b"\xd0\xcf\x11\xe0"}
    assert bare.get(links[0]).status_code == 404                     # no header: nothing
    for d in _re.findall(r'/account/documents/([0-9a-f]{10})"', page):
        c.post(f"/account/documents/{d}/delete")
    assert "No documents yet" in c.get("/account").text
    assert all(bare.get(l, headers=head).status_code == 404 for l in links)


def test_admin_sees_which_workers_are_alive(client):
    from jobhunter.multiuser.worker import Worker
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    w = Worker(engine=engine, files=object(), box=object(), name="cv-worker-1", kinds=["tailor", "match"])
    w.say_alive()
    page = c.get("/admin").text
    assert "Background workers" in page and "tailor,match" in page and "cv-worker-1" in page


def test_a_failed_cv_does_not_use_up_the_daily_limit(env):
    from jobhunter.multiuser.tailoring import run_tailor
    engine, files, box, tmp = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("my-own-key-123456789"), hint=""))
    save_postings(engine, [job(1)], "germany")
    run_match(engine, a)

    def broken(*a, **k):
        raise TypeError("list indices must be integers or slices, not str")
    for _ in range(3):
        with pytest.raises(TypeError):
            run_tailor(engine, files, box, a, job(1).uid, tailor_fn=broken)
    with engine.connect() as conn:
        used = conn.execute(select(func.coalesce(func.sum(schema.usage.c.count), 0))
                            .where(schema.usage.c.user_id == a)).scalar()
    assert used == 0


def test_saving_the_auto_cv_number_asks_the_worker_to_start(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    c.post("/account/auto-cvs", data={"limit": "25"})
    with engine.connect() as conn:
        kinds = [r[0] for r in conn.execute(select(schema.tasks.c.kind))]
    assert "match" in kinds


def test_a_worker_busy_with_a_long_search_still_shows_alive(client):
    import json as _json
    from jobhunter.multiuser.worker import Worker
    c, engine, tmp = client
    w = Worker(engine=engine, files=object(), box=object(), name="w1", kinds=None)
    w.current = ({"id": 1, "kind": "collect", "attempts": 1}, 0.0)
    w.heartbeat()
    with engine.connect() as conn:
        v = _json.loads(conn.execute(select(schema.service_settings.c.value)
                                     .where(schema.service_settings.c.name == "alive:all")).scalar())
    assert v["busy"] == "collect"


def test_no_limit_for_my_own_cvs(client):
    from urllib.parse import unquote
    c, engine, tmp = client
    sign_up(c, tmp)
    r = c.post("/account/auto-cvs", data={"limit": "1000"}, follow_redirects=False)
    assert "no daily limit" in unquote(r.headers["location"])
    r = c.post("/account/cv-limit", data={"limit": "1000"}, follow_redirects=False)
    assert "no daily limit" in unquote(r.headers["location"])
    with engine.connect() as conn:
        row = conn.execute(select(schema.users.c.auto_cvs, schema.users.c.daily_tailor_limit)).first()
    assert tuple(row) == (1000, 1000)


def test_muse_sends_the_full_ad_and_only_fitting_jobs_stay(env):
    """A LinkedIn snippet job: the assistant sends the whole ad, the fit check runs at once for that one job,
    no automatic CV is queued (CVs only when asked: no money spent on jobs that will not be applied to)."""
    from jobhunter.multiuser.fitcheck import save_ad_text
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com", config=CONFIG + "  max_years_experience: 2\n")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    snippet3, snippet2 = job(3), job(2)
    snippet3.description = snippet2.description = "Short LinkedIn snippet."
    save_postings(engine, [snippet3, snippet2], "germany")
    run_match(engine, a)
    ai = FakeAI()
    assert save_ad_text(engine, box, a, snippet3.uid, "too short", client=ai) == {"skipped": "too short to be a full ad"}
    full3 = "Acme 3 is hiring a Data Analyst. " + "You need Python and Databricks and 5 years of experience. " * 10
    full2 = "Acme 2 is hiring a Data Analyst. " + "You need Python and Databricks, 1 year is fine. " * 10
    r3 = save_ad_text(engine, box, a, snippet3.uid, full3, client=ai)
    r2 = save_ad_text(engine, box, a, snippet2.uid, full2, client=ai)
    assert r3["read"] == 1 and r2["read"] == 1 and ai.calls == 2          # one job each, nothing else
    with engine.connect() as conn:
        rows = {r.posting_uid: r for r in conn.execute(select(schema.matches).where(schema.matches.c.user_id == a))}
        desc = conn.execute(select(schema.postings.c.description).where(schema.postings.c.uid == snippet2.uid)).scalar()
        tailor = conn.execute(select(func.count()).select_from(schema.tasks).where(schema.tasks.c.kind == "tailor")).scalar()
    assert rows[snippet3.uid].status == "skipped" and "5+ years" in rows[snippet3.uid].excluded_reason
    assert rows[snippet2.uid].status == "new" and "All required skills: yes" in rows[snippet2.uid].ai_summary
    assert desc.startswith("Acme 2 is hiring") and tailor == 0
    b = add_user(engine, "b@example.com")                               # someone else cannot write into my jobs
    assert save_ad_text(engine, box, b, snippet2.uid, full2, client=ai) == {"skipped": "not in this user's list"}


def test_muse_can_send_an_ad_through_the_connector(client):
    import re as _re
    from fastapi.testclient import TestClient
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.connect() as conn:
        me = conn.execute(select(schema.users.c.id)).scalar()
    with engine.begin() as conn:
        conn.execute(schema.postings.insert().values(uid="snip123456", title="Data Analyst", company="X", region="germany",
                                                     location="Berlin", url="https://www.linkedin.com/jobs/view/1",
                                                     closed=False, description="snippet"))
        conn.execute(schema.matches.insert().values(user_id=me, posting_uid="snip123456", score=40, status="new"))
    muse = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Muse"}).text).group(1)
    bare = TestClient(c.app)
    head = {"Authorization": f"Bearer {muse}"}

    def call(args):
        return bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                    "params": {"name": "save_ad_text", "arguments": args}}).json()
    short = call({"job_id": "snip123456", "text": "Data Analyst in Berlin"})
    assert short["result"]["isError"] and "at least 300" in short["result"]["content"][0]["text"]
    ok = call({"job_id": "snip123456", "text": "We need SQL and Python. " * 30})
    assert not ok["result"]["isError"] and "job_details" in ok["result"]["content"][0]["text"]
    with engine.connect() as conn:
        t = conn.execute(select(schema.tasks.c.kind, schema.tasks.c.payload).where(schema.tasks.c.kind == "adtext")).first()
    assert t and json.loads(t.payload)["posting"] == "snip123456"


def test_dates_in_a_profile_do_not_break_cvs():
    import json as _json
    from jobhunter.multiuser.collect import user_settings
    s = user_settings("personal: {first_name: A, last_name: B}\neducation:\n  - {degree: M.Sc., end: 2026-12-01}\n", "")
    assert s.profile["education"][0]["end"] == "2026-12-01"
    _json.dumps(s.profile)                                     # the CV maker sends the profile as JSON


def test_adding_a_tool_to_the_profile_does_not_pay_for_reading_ads_again(env):
    import yaml as _yaml
    from jobhunter import aicheck
    from jobhunter.multiuser.collect import user_settings
    from jobhunter.multiuser.fitcheck import rekey_checks
    engine, _, box, _ = env
    prof = {"personal": {"name": "A"}, "skills": {"Tools": "Git, Gitea"}, "experience": [
        {"title": "Analyst", "company": "X", "dates": "2024", "bullets": [{"text": "Built dbt models."}]}]}
    text = _yaml.safe_dump(prof)
    row = {"uid": "p1", "title": "Data Analyst", "company": "C", "description": "full ad " * 50}
    a = add_user(engine, "a@example.com", profile=text, config="")
    with engine.begin() as conn:
        conn.execute(schema.postings.insert().values(uid="p1", title=row["title"], company="C", location="Berlin",
                                                     region="germany", url="https://e.com", closed=False,
                                                     description=row["description"], collected_at=time.time()))
        old = aicheck.legacy_key_for(row, user_settings(text, "").profile)
        conn.execute(schema.ai_checks.insert().values(user_id=a, posting_uid="p1", at=time.time(), key=old, result="{}"))
    assert rekey_checks(engine) == 1 and rekey_checks(engine) == 0        # once; then nothing to do
    prof["skills"]["Tools"] = "Git, GitHub, Gitea"                        # one tool added
    with engine.connect() as conn:
        key = conn.execute(select(schema.ai_checks.c.key)).scalar()
    assert key == aicheck.key_for(row, user_settings(_yaml.safe_dump(prof), "").profile)   # still valid: free
    prof["experience"][0]["bullets"].append({"text": "Led a Snowflake migration."})          # real change: read again
    assert key != aicheck.key_for(row, user_settings(_yaml.safe_dump(prof), "").profile)
    v = aicheck.verdict({"requirements": [{"skill": "GitHub", "required": True, "candidate_has": False}]},
                        {"_profile": user_settings(_yaml.safe_dump({**prof, "skills": {"Tools": "Git, GitHub"}}), "").profile})
    assert "GitHub" in v["have"] and not v["skip"]                                          # counted without the AI


def test_years_in_a_full_ad_go_to_the_ai_not_a_quick_skip(env):
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com", config=CONFIG + "  max_years_experience: 2\n")
    ad = job(7, desc="We use Python and SQL every day. " * 10 + "Requirements: 3+ years of experience in SQL.")
    save_postings(engine, [ad], "germany")
    run_match(engine, a)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "skipped"     # no AI key: quick rule
    b = add_user(engine, "b@example.com", config=CONFIG + "  max_years_experience: 2\n")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=b, name="ai_key", value=box.seal("k" * 30), hint=""))
    run_match(engine, b)
    with engine.connect() as conn:
        st = conn.execute(select(schema.matches.c.status).where(schema.matches.c.user_id == b)).scalar()
    assert st == "new"                                     # with an AI key the fit check reads the years


def test_a_careers_site_is_read_once_per_search_for_both_countries(monkeypatch):
    import requests
    from jobhunter.collectors.base import make_session, shared_reads
    calls = []

    def fake(self, method, url, *a, **kw):
        calls.append(url)
        r = requests.models.Response()
        r.status_code, r._content = 200, b'{"jobs": []}'
        return r
    monkeypatch.setattr(requests.Session, "request", fake)
    with shared_reads():
        make_session().get("https://boards-api.greenhouse.io/v1/boards/x/jobs", params={"content": "true"})
        make_session().get("https://boards-api.greenhouse.io/v1/boards/x/jobs", params={"content": "true"})  # India
        make_session().get("https://x.wd3.myworkdayjobs.com/a", params={"country": "IN"})      # different: read
    assert len(calls) == 2
    make_session().get("https://boards-api.greenhouse.io/v1/boards/x/jobs", params={"content": "true"})
    assert len(calls) == 3                                   # next search reads it fresh


def test_alert_emails_already_read_are_not_read_again(env):
    from jobhunter.multiuser.collect import _alerts_seen, _alerts_seen_save, read_mailboxes
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="mailbox", hint="",
                     value=box.seal(json.dumps({"address": "a@gmail.com", "password": "x"}))))
    got = []

    def fetch(cfg, address, password):
        got.append(set(cfg["_seen"]))
        new = [m for m in ("<m1>", "<m2>") if m not in cfg["_seen"]]
        cfg["_read_now"].extend(new)
        return []
    with engine.connect() as conn:
        people = [dict(r) for r in conn.execute(select(schema.users.c.id, schema.users.c.region, schema.users.c.role,
                  schema.profiles.c.profile_yaml, schema.profiles.c.config_yaml)
                  .join(schema.profiles, schema.profiles.c.user_id == schema.users.c.id)).mappings()]
    read_mailboxes(engine, box, people, fetch=fetch, replies=None)
    read_mailboxes(engine, box, people, fetch=fetch, replies=None)
    assert got == [set(), {"<m1>", "<m2>"}] and _alerts_seen(engine, box, a) == {"<m1>", "<m2>"}


def test_alert_email_reader_skips_seen_messages(monkeypatch):
    from jobhunter.collectors import email_alerts
    bodies = {b"1": b"Message-ID: <m1>\r\nFrom: jobs-noreply@linkedin.com\r\nSubject: a\r\n\r\nhi",
              b"2": b"Message-ID: <m2>\r\nFrom: jobs-noreply@linkedin.com\r\nSubject: b\r\n\r\nhi"}
    opened = []

    class Imap:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): pass
        def select(self, *a, **k): pass
        def search(self, *a): return "OK", [b"1 2"]
        def fetch(self, nums, what):
            if b"MESSAGE-ID" in what.encode() if isinstance(what, str) else False:
                return "OK", [(n + b" (BODY[HEADER] {10}", bodies[n].split(b"\r\n\r\n")[0] + b"\r\n\r\n") for n in nums.split(b",")]
            opened.append(nums)
            return "OK", [(nums + b" (BODY[] {10}", bodies[nums])]
    monkeypatch.setattr(email_alerts.imaplib, "IMAP4_SSL", Imap)
    monkeypatch.setattr(email_alerts, "all_senders", lambda cfg: ["linkedin.com"])
    read = []
    email_alerts.fetch({"_seen": {"<m1>"}, "_read_now": read}, "a@gmail.com", "pw")
    assert opened == [b"2"] and read == ["<m2>"]


def test_big_searched_sites_are_read_every_two_hours_only(env):
    from jobhunter.multiuser import collect as c
    engine = env[0]
    assert c._big_boards_due(engine)
    c._big_boards_done(engine)
    assert not c._big_boards_due(engine)
    with engine.begin() as conn:
        conn.execute(schema.service_settings.update().values(updated_at=time.time() - c.BIG_EVERY))
    assert c._big_boards_due(engine)


def test_india_searches_the_users_titles_not_internships(monkeypatch):
    from types import SimpleNamespace
    from jobhunter import collectors
    seen = []
    monkeypatch.setattr(collectors.ats, "fetch_company", lambda s, board: seen.append(board) or [])
    monkeypatch.setattr(collectors, "fill_missing_descriptions", lambda *a, **k: None)
    src = {"companies": [{"name": "W", "ats": "workday", "slug": "w/x", "host": "w.wd3.myworkdayjobs.com"},
                         {"name": "G", "ats": "greenhouse", "slug": "g"}],
           "arbeitsagentur": {"enabled": False, "queries": ["data analyst"]}, "big_companies": False,
           "discover_companies": False}
    src["englishjobs"] = {"enabled": False}
    for flag, names in ((False, {"W", "G"}), (True, {"G"})):
        seen.clear()
        st = SimpleNamespace(sources={**src, "skip_searched_boards": flag}, config={"search": {"region": "india"}},
                             search={"region": "india"})
        try:
            collectors.collect_all(st)
        except Exception:
            pass
        assert names <= {b["name"] for b in seen}
        if flag:
            assert not [b for b in seen if b["ats"] in ("workday", "successfactors", "smartrecruiters")]
        else:
            assert next(b for b in seen if b["name"] == "W")["queries"] == ["data analyst"]


def test_muse_must_say_why_it_skips_and_sees_ads_to_read(env):
    from jobhunter.multiuser import adcheck, mcp
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com")
    save_postings(engine, [job(1), job(2, desc="short")], "germany")
    run_match(engine, a)
    user = {"id": a, "role": "admin", "daily_tailor_limit": 10}
    as_user = lambda eng, uid: eng.begin()                       # noqa: E731
    text, err = mcp.call_tool(engine, as_user, user, "set_status", {"job_id": job(1).uid[:10], "status": "skipped"})
    assert err and "reason" in text
    text, err = mcp.call_tool(engine, as_user, user, "set_status",
                              {"job_id": job(1).uid[:10], "status": "skipped", "reason": "needs German C1"})
    assert not err
    with engine.begin() as conn:
        assert conn.execute(select(schema.matches.c.excluded_reason).where(
            schema.matches.c.posting_uid == job(1).uid)).scalar() == "Skipped by Muse: needs German C1"
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == job(2).uid)
                     .values(status="skipped", excluded_reason="ad could not be read (the page was not the job ad; "
                                                              "Pocket tried 2026-12-15)"))
        conn.execute(schema.postings.update().where(schema.postings.c.uid == job(2).uid)
                     .values(url="https://www.linkedin.com/jobs/view/1/"))
    assert adcheck.to_muse(engine) == 1 and adcheck.to_muse(engine) == 0
    text, _ = mcp.call_tool(engine, as_user, user, "list_jobs", {"status": "to_read"})
    assert job(2).uid[:10] in text and "save_ad_text" in text


def test_low_keyword_score_is_not_a_skip_when_the_ai_can_read_the_ad(env):
    from jobhunter.multiuser import adcheck
    engine, _, box, _ = env
    a = add_user(engine, "a@example.com", config=CONFIG.replace("min_score: 0", "min_score: 99"))
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
    save_postings(engine, [job(1)], "germany")
    run_match(engine, a)
    with engine.connect() as conn:
        assert conn.execute(select(schema.matches.c.status)).scalar() == "new"          # read and checked first
    with engine.begin() as conn:
        conn.execute(schema.matches.update().values(status="skipped", excluded_reason="low match score (40)"))
    assert adcheck.low_scores_to_check(engine) == 1 and adcheck.low_scores_to_check(engine) == 0


def test_cv_works_when_languages_and_skills_are_written_as_tables():
    import yaml as _yaml
    from jobhunter.multiuser.collect import user_settings
    from jobhunter.tailor import fallback_de, fallback
    prof = {"personal": {"name": "N", "city": "Berlin"},
            "languages": [{"language": "German", "level": "B1"}, {"language": "English", "level": "C1"}],
            "certifications": [{"name": "AWS CCP", "year": 2025}],
            "skills": {"Tools": [{"name": "Python"}, "SQL"], "BI": "Power BI, Tableau"},
            "experience": [{"title": "Analyst", "company": "X", "dates": "2024", "bullets": [{"text": "Built SQL."}]}]}
    p = user_settings(_yaml.safe_dump(prof), "").profile
    assert p["languages"] == ["German (B1)", "English (C1)"] and p["skills"]["BI"] == ["Power BI", "Tableau"]
    job = {"title": "Datenanalyst", "company": "Y", "description": "Python und SQL " * 30}
    assert fallback_de(p, job).letter_paragraphs and fallback(p, job).letter_paragraphs


def test_search_result_pages_from_alert_emails_are_not_jobs():
    from jobhunter.collectors.email_alerts import not_a_job
    from jobhunter.models import Job
    J = lambda t, c, u="https://x": Job(source="email", external_id="1", company=c, title=t, url=u)   # noqa: E731
    assert not_a_job(J("Data Scientist / Berlin / Festanstellung", "Deine Suchergebnisse für (Junior Data Engineer)"))
    assert not_a_job(J("Data Analyst,", "", "https://postoffice.hirist.com/CL0/https:%2F%2Fwww.hirist.com%2Fk%2F"
                                           "data-analyst-jobs-17730.html%3Fref=ep_weekly"))
    assert not not_a_job(J("Data Analyst (m/w/d)", "HyPlus Solutions GmbH"))


def test_office_days_are_not_an_eligibility_problem_and_wrong_pages_go_to_muse():
    from jobhunter import aicheck
    reqs = lambda skill: {"requirements": [{"skill": "SQL", "required": True, "candidate_has": True},   # noqa: E731
                                           {"skill": skill, "required": True, "candidate_has": False,
                                            "eligibility": True}]}
    assert not aicheck.verdict(reqs("Presence at Berlin office (hybrid, 3 days/week)"), {})["skip"]
    assert aicheck.verdict(reqs("EU citizenship"), {})["skip"].startswith("AI check: not eligible")
    assert aicheck.verdict({"requirements": []}, {})["skip"].startswith(aicheck.NOT_THE_AD)


def test_a_job_in_india_is_not_an_eligibility_problem():
    from jobhunter import aicheck
    r = {"requirements": [{"skill": "SQL", "required": True, "candidate_has": True},
                          {"skill": "Based in Bangalore, India (job location)", "required": True,
                           "candidate_has": False, "eligibility": True}]}
    assert not aicheck.verdict(r, {})["skip"]


def test_admin_sees_when_and_why_tasks_failed(client):
    """49 failed CV tasks showed no error and no time: the page could not tell old failures from new ones."""
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
        old = queue.enqueue(conn, "tailor", {}, None, dedupe_key="old")
        new = queue.enqueue(conn, "tailor", {}, None, dedupe_key="new")
    with engine.begin() as conn:
        conn.execute(schema.tasks.update().where(schema.tasks.c.id == old).values(
            status="failed", error="TypeError: old one", finished_at=schema.now() - 3 * 86400))
        conn.execute(schema.tasks.update().where(schema.tasks.c.id == new).values(
            status="failed", error="Traceback ...\nKeyError: 'stack'", finished_at=schema.now() - 600))
    seen = queue.failures(engine)["tailor"]
    assert seen["recent"] == 1 and seen["last"] == "KeyError: 'stack'"
    page_ = c.get("/admin").text
    assert "failed (24 h)" in page_ and "KeyError: &#x27;stack&#x27; (10 min ago)" in page_


def _failed_cvs(engine, uid, ages):
    """One failed CV task per age (seconds ago)."""
    with engine.begin() as conn:
        for i, age in enumerate(ages):
            tid = queue.enqueue(conn, "tailor", {"posting": f"p{i}"}, uid, dedupe_key=f"f{i}")
            conn.execute(schema.tasks.update().where(schema.tasks.c.id == tid).values(
                status="failed", finished_at=time.time() - age, error="KeyError: 'stack'"))


def test_old_failures_do_not_keep_warning(env):
    """After a fix the alert kept emailing for a day: it counted failures up to 24 hours old (19 Dec 2026)."""
    from jobhunter.multiuser import health
    engine = env[0]
    a = add_user(engine, "boss@example.com")
    _failed_cvs(engine, a, [7 * 3600, 9 * 3600, 12 * 3600, 20 * 3600, 23 * 3600])   # many, but none for 7 hours
    assert "failed" not in health.problems(engine)


def test_failures_still_happening_warn_with_the_time_of_the_newest(env):
    from jobhunter.multiuser import health
    engine = env[0]
    a = add_user(engine, "boss@example.com")
    _failed_cvs(engine, a, [20 * 60, 5 * 3600, 23 * 3600])
    text = health.problems(engine)["failed"]
    assert "3 background tasks failed in the last 24 hours" in text and "KeyError: 'stack'" in text
    assert "newest 20 minutes ago" in text


def test_a_fixed_failure_gets_its_all_clear_after_six_quiet_hours_and_no_repeat(env):
    from jobhunter.multiuser import health
    engine = env[0]
    a = add_user(engine, "boss@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(role="admin"))
        tid = queue.enqueue(conn, "collect", {}, None)
        conn.execute(schema.tasks.update().where(schema.tasks.c.id == tid).values(status="done", finished_at=time.time()))
    _failed_cvs(engine, a, [60, 3600, 2 * 3600])
    sent = []
    send = lambda to, subject, body: sent.append(subject) or True                   # noqa: E731
    health.check(engine, send)
    assert len(sent) == 1 and "3 background tasks failed" in sent[0]
    with engine.begin() as conn:                                # the fix is in: five hours later, still inside the day
        conn.execute(schema.tasks.update().where(schema.tasks.c.kind == "tailor").values(
            finished_at=schema.tasks.c.finished_at - 5 * 3600))
    health.check(engine, send)
    assert len(sent) == 1                                       # 5 hours quiet: not yet called fixed, not repeated
    with engine.begin() as conn:                                # seven hours after the last failure
        conn.execute(schema.tasks.update().where(schema.tasks.c.kind == "tailor").values(
            finished_at=schema.tasks.c.finished_at - 2 * 3600))
    health.check(engine, send)
    assert sent[-1] == "Job Hunter: all good again" and len(sent) == 2
    health.check(engine, send)
    assert len(sent) == 2
