import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobhunter import webapp

ORIGIN = {"origin": "http://testserver"}
PROFILE = (Path(__file__).parent / "fixtures" / "profile.yaml").read_text(encoding="utf-8").replace(
    "Jane", "Asha").replace("Doe", "Rao")


class NoPrograms(webapp.Programs):
    def dashboard(self, uid):          # replaced in tests that need a real one
        raise AssertionError("dashboard should not start")


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "WEB_DIR", tmp_path / "web")
    progs = NoPrograms()
    app = webapp.create_gateway(progs, start_scheduler=False)
    return TestClient(app), progs


def signup(client, email="a@example.com", pw="correct horse 1"):
    return client.post("/signup", data={"invite": webapp.invite_code(), "email": email, "password": pw},
                       headers=ORIGIN, follow_redirects=False)


def test_everything_needs_a_login(web):
    client, _ = web
    for path in ("/", "/job/x", "/file/x/cv", "/account", "/charts"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", path


def test_signup_needs_the_invite_code_and_a_real_password(web):
    client, _ = web
    r = client.post("/signup", data={"invite": "guess", "email": "x@example.com", "password": "long enough pw"},
                    headers=ORIGIN)
    assert r.status_code == 403
    assert client.post("/signup", data={"invite": webapp.invite_code(), "email": "x@example.com", "password": "short"},
                       headers=ORIGIN).status_code == 400
    r = signup(client)
    assert r.status_code == 303 and r.headers["location"] == "/account" and "jh_session" in r.cookies
    users = webapp.load_users()
    [(uid, u)] = users.items()
    assert u["email"] == "a@example.com" and "correct horse" not in str(u)            # only a hash is stored
    assert (webapp.home(uid) / "config").is_dir()


def test_other_websites_cannot_post_for_a_user(web):
    client, _ = web
    r = client.post("/signup", data={"invite": webapp.invite_code(), "email": "y@example.com", "password": "x" * 12},
                    headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_login_is_rate_limited(web):
    client, _ = web
    signup(client)
    client.cookies.clear()
    codes = [client.post("/login", data={"email": "a@example.com", "password": "wrong"}, headers=ORIGIN).status_code
             for _ in range(10)]
    assert codes[0] == 401 and codes[-1] == 429


def test_keys_and_profile_are_saved_in_the_users_own_folder_only(web):
    client, _ = web
    signup(client)
    uid = next(iter(webapp.load_users()))
    client.post("/account/keys", data={"ai_key": "AIzaTESTKEY123", "gmail": "a@gmail.com", "gmail_pw": "abcd efgh"},
                headers=ORIGIN)
    keys = webapp.read_keys(uid)
    assert keys == {"GEMINI_API_KEY": "AIzaTESTKEY123", "GMAIL_ADDRESS": "a@gmail.com", "GMAIL_APP_PASSWORD": "abcdefgh"}
    page = client.get("/account").text
    assert "AIzaTESTKEY123" not in page and "saved" in page                            # keys never shown again
    r = client.post("/account/profile", data={"text": "personal: [this is: broken"}, headers=ORIGIN)
    assert "Typing mistake" in r.text and not (webapp.home(uid) / "config" / "profile.yaml").exists()
    r = client.post("/account/profile", data={"text": PROFILE}, headers=ORIGIN)
    assert "profile.yaml saved" in r.text
    assert webapp.is_ready(uid) == (True, [])


def test_owner_keys_never_reach_a_users_programs(monkeypatch, tmp_path):
    monkeypatch.setattr(webapp, "WEB_DIR", tmp_path / "web")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "owner-secret")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "owner-pw")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://jobhunter:jobhunter@127.0.0.1:5433/jobhunter")
    uid = webapp.create_user("b@example.com", "x" * 12)
    env = webapp.user_env(uid)
    assert "owner-secret" not in env.values() and "owner-pw" not in env.values() and "DATABASE_URL" not in env
    assert env["JOBHUNTER_HOME"] == str(webapp.home(uid)) and env["JOBHUNTER_WEB"] == "1"


def test_a_user_folder_is_fully_separate(tmp_path):
    """Job Hunter started with JOBHUNTER_HOME uses only that folder: its own settings, keys and job list."""
    home = tmp_path / "u1"
    (home / "config").mkdir(parents=True)
    (home / "config" / "profile.yaml").write_text(PROFILE, encoding="utf-8")
    (home / ".env").write_text("GEMINI_API_KEY=AIzaUSERKEY\n", encoding="utf-8")
    code = ("from jobhunter import config; s = config.load_settings(); "
            "print(config.CONFIG_DIR, config.DATA_DIR, s.database_url, s.env('ANTHROPIC_API_KEY'), sep='|')")
    env = {k: v for k, v in os.environ.items() if not webapp.SECRET_ENV.search(k)}
    env["JOBHUNTER_HOME"] = str(home)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                         cwd=str(Path(__file__).parents[1])).stdout.strip().split("|")
    assert out == [str(home / "config"), str(home / "data"), f"sqlite:///{home / 'data' / 'jobs.db'}", "AIzaUSERKEY"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_each_user_sees_only_their_own_dashboard(tmp_path, monkeypatch):
    """Two users, two real dashboards behind the gateway: neither can reach the other's jobs."""
    monkeypatch.setattr(webapp, "WEB_DIR", tmp_path / "web")
    monkeypatch.setattr(webapp, "FIRST_PORT", _free_port())
    progs = webapp.Programs()
    client_a = TestClient(webapp.create_gateway(progs, start_scheduler=False))
    client_b = TestClient(webapp.create_gateway(progs, start_scheduler=False))
    signup(client_a, "a@example.com")
    signup(client_b, "b@example.com")
    users = {u["email"]: uid for uid, u in webapp.load_users().items()}
    from jobhunter.models import Job
    from jobhunter.storage import Store
    for email, title in (("a@example.com", "Alice Data Analyst"), ("b@example.com", "Bob BI Engineer")):
        uid = users[email]
        (webapp.home(uid) / "config" / "profile.yaml").write_text(PROFILE, encoding="utf-8")
        webapp.save_keys(uid, {"GEMINI_API_KEY": "AIzaFAKE"})
        Store(f"sqlite:///{webapp.home(uid) / 'data' / 'jobs.db'}").save(
            [Job("t", title, "Acme", title, "https://x/" + title.split()[0])])
    try:
        page_a = client_a.get("/?age=all").text
        page_b = client_b.get("/?age=all").text
        assert "Alice Data Analyst" in page_a and "Bob BI Engineer" not in page_a
        assert "Bob BI Engineer" in page_b and "Alice Data Analyst" not in page_b
        assert "Sign out" in page_a
    finally:
        for proc in progs.dash.values():
            proc.terminate()
