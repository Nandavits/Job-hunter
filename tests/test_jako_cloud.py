"""Pocket on the server: only the owner gets in (via Job Hunter), and Hawkeye uses the server job list."""
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jako.hearing import Ears
from jako.server import create_app
from jobhunter.models import Job
from jobhunter.multiuser import schema
from jobhunter.multiuser.collect import run_match, save_postings
from jobhunter.multiuser.security import SecretBox, hash_password, sign

from tests.test_jako_hearing import FakeVoice, FakeWhisper


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("MULTI_KEY_DIR", str(tmp_path / "keys"))
    url = f"sqlite:///{tmp_path / 'multi.db'}"
    monkeypatch.setenv("MULTI_DATABASE_URL", url)
    engine = schema.make_engine(url)
    schema.migrate(engine)
    with engine.begin() as conn:
        for uid, email, role in (("uboss", "boss@example.com", "admin"), ("ufriend", "friend@example.com", "user")):
            conn.execute(schema.users.insert().values(
                id=uid, email=email, name="", password_hash=hash_password("x" * 12), email_verified=True, role=role,
                session_version=1, region="germany", matched_upto=0, daily_tailor_limit=2, disabled=False,
                created_at=time.time()))
            conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml="skills: [Python]\n",
                                                         config_yaml="search:\n  from_profile: false\n  title_keywords: [data]\n  min_score: 0\n  anywhere_in_germany: true\n"))
        box = SecretBox()
        conn.execute(schema.secrets_table.insert().values(user_id="uboss", name="ai_key", value=box.seal("sk-ant-" + "k" * 30), hint=""))
        conn.execute(schema.service_settings.insert().values(
            name="mailbox", hint="", value=box.seal(json.dumps({"address": "boss@example.com", "password": "abcd" * 4}))))
    return engine


def cloud_cfg(tmp_path):
    from jako.cloud import load_owner_secrets
    cfg = SimpleNamespace(data_dir=tmp_path, cloud=True, owner_email="boss@example.com", api_key="", gmail_address="",
                          gmail_password="", jobhunter_url="https://jobs.example", hands_token="t" * 32)
    load_owner_secrets(cfg)
    return cfg


class Brain:
    def __init__(self, cfg):
        self.cfg = cfg


def test_owner_secrets_come_from_job_hunter(db, tmp_path):
    cfg = cloud_cfg(tmp_path)
    assert cfg.api_key == "sk-ant-" + "k" * 30
    assert cfg.gmail_address == "boss@example.com" and cfg.gmail_password == "abcd" * 4
    assert cfg.jobs_owner_id == "uboss"


def test_only_the_owner_gets_in_through_a_job_hunter_ticket(db, tmp_path):
    cfg = cloud_cfg(tmp_path)
    app = create_app(Brain(cfg), voice=FakeVoice(True), ears=Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "")))
    c = TestClient(app, base_url="https://jako.example")
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://jobs.example/jako"
    assert c.get("/api/team").status_code == 401
    assert c.get("/api/health").status_code == 200                    # the laptop link checks this
    assert c.get("/api/hands/poll").status_code == 401                 # but needs its own token
    friend = sign({"u": "ufriend"}, "jako-ticket", 120)
    c.get(f"/login?t={friend}", follow_redirects=False)
    assert "jako_s" not in c.cookies                                     # not the owner: no way in
    wrong_kind = sign({"u": "uboss"}, "verify", 120)
    c.get(f"/login?t={wrong_kind}", follow_redirects=False)
    assert "jako_s" not in c.cookies
    r = c.get(f"/login?t={sign({'u': 'uboss'}, 'jako-ticket', 120)}", follow_redirects=False)
    assert r.status_code == 303 and "jako_s" in c.cookies
    assert c.get("/api/team").status_code == 200


def test_hawkeye_uses_the_owners_server_jobs(db, tmp_path):
    from jako.cloud import ServerJobs
    jobs = [Job(source="greenhouse", external_id=str(n), company=f"Acme {n}", title="Data Engineer",
                url=f"https://e.com/{n}", location="Berlin", description="Python and SQL. " * 20) for n in (1, 2)]
    save_postings(db, jobs, "germany")
    run_match(db, "uboss"), run_match(db, "ufriend")
    store = ServerJobs("uboss", db)
    rows = store.list()
    assert {r["company"] for r in rows} == {"Acme 1", "Acme 2"}
    store.mark_applied(jobs[0].uid)
    store.update(jobs[1].uid, status="interview", score=99)             # only the status may change
    with db.connect() as conn:
        mine = dict(conn.execute(schema.matches.select().with_only_columns(
            schema.matches.c.posting_uid, schema.matches.c.status).where(schema.matches.c.user_id == "uboss")).all())
        theirs = set(conn.execute(schema.matches.select().with_only_columns(schema.matches.c.status)
                                  .where(schema.matches.c.user_id == "ufriend")).scalars())
    assert mine == {jobs[0].uid: "applied", jobs[1].uid: "interview"} and theirs == {"new"}


def test_job_hunter_hands_the_owner_over_to_jako(tmp_path, monkeypatch):
    from tests.test_multiuser import sign_up
    from jobhunter.multiuser.api import create_app as jh_app
    from jobhunter.multiuser.files import LocalFiles
    from jobhunter.multiuser.security import unsign
    monkeypatch.setenv("MULTI_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("MULTI_SIGNUP", "invite")
    monkeypatch.setenv("MULTI_PUBLIC_URL", "http://testserver")
    monkeypatch.setenv("JAKO_PUBLIC_URL", "https://jako.example")
    engine = schema.make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    schema.migrate(engine)
    c = TestClient(jh_app(engine=engine, files=LocalFiles(tmp_path / "f"), box=SecretBox()))
    c.headers["origin"] = "http://testserver"
    sign_up(c, tmp_path, "boss@example.com")
    assert c.get("/jako", follow_redirects=False).status_code == 404   # normal users: no Pocket
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
    r = c.get("/jako", follow_redirects=False)
    assert r.headers["location"].startswith("https://jako.example/login?t=")
    from urllib.parse import unquote
    ticket = unquote(r.headers["location"].split("t=", 1)[1])
    assert unsign(ticket, "jako-ticket")["u"]


def test_laptop_link_uses_the_server_only_over_https(tmp_path):
    from jako.hands import cloud_link
    f = tmp_path / "jako-cloud.json"
    assert cloud_link(f) is None
    f.write_text(json.dumps({"url": "http://jako.example", "token": "t" * 40}))
    assert cloud_link(f) is None                                       # never over plain http
    f.write_text(json.dumps({"url": "https://jako.example/", "token": "short"}))
    assert cloud_link(f) is None
    f.write_text(json.dumps({"url": "https://jako.example/", "token": "t" * 40}))
    assert cloud_link(f) == ("https://jako.example", "t" * 40)


def test_sahaya_installs_as_an_app_and_sends_push_notifications(db, tmp_path, monkeypatch):
    """Home screen app: install files open to the phone, push sign-up only for the signed-in owner."""
    from jobhunter.multiuser import push
    cfg = cloud_cfg(tmp_path)
    app = create_app(Brain(cfg), voice=FakeVoice(True), ears=Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "")))
    c = TestClient(app, base_url="https://jako.example")
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["short_name"] == "Pocket" and m.json()["display"] == "standalone"
    assert c.get("/sw.js").headers["content-type"].startswith("application/javascript")
    assert c.get("/icon-512.png").content[:4] == b"\x89PNG" and c.get("/apple-touch-icon.png").status_code == 200
    assert c.get("/secrets.txt", follow_redirects=False).status_code in (303, 401, 404)   # only the listed files
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "BPk" + "x" * 84, "auth": "a" * 22}}
    assert c.post("/api/push/subscribe", json={"subscription": sub}).status_code == 401   # not signed in
    c.get(f"/login?t={sign({'u': 'uboss'}, 'jako-ticket', 120)}", follow_redirects=False)
    key = c.get("/api/push/key").json()["key"]
    assert len(key) > 80                                                   # the server's public VAPID key
    pushed = []

    def fake_webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl):
        pushed.append((subscription_info["endpoint"], json.loads(data)))
    import pywebpush
    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    r = c.post("/api/push/subscribe", json={"subscription": sub, "device": "Android"})
    assert r.status_code == 200 and r.json()["sent"] == 1 and pushed[0][1]["title"] == "Pocket"
    assert push.devices(db, "uboss") == 1 and push.devices(db, "ufriend") == 0
    with db.connect() as conn:                                            # kept sealed
        raw = " ".join(v for (v,) in conn.execute(select(schema.secrets_table.c.value)))
    assert "fcm.googleapis.com" not in raw
    from jobhunter.multiuser import autoapply
    assert "app" in autoapply.notify(db, SecretBox(), "uboss", "Pocket: applied 2, needs you 1.")
    assert pushed[-1][1]["body"].startswith("Pocket: applied 2")


def test_a_removed_device_is_forgotten(db):
    from jobhunter.multiuser import push
    box = SecretBox()
    push.subscribe(db, box, "uboss", {"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "p", "auth": "a"}})

    class Gone(Exception):
        response = SimpleNamespace(status_code=410)

    def gone(**kw):
        raise Gone()
    assert push.send(db, box, "uboss", "t", "b", webpush=gone) == 0
    assert push.devices(db, "uboss") == 0


def test_pocket_auto_apply_switch_without_laptop():
    from jako.skills import Skills, TOOLS

    class Store:
        def __init__(self): self.calls = []
        def autoapply(self, action): self.calls.append(action); return f"Automatic applying is {action}."

    assert any(t["name"] == "auto_apply" for t in TOOLS)
    s = Skills.__new__(Skills)
    s._store_obj = Store()
    s._store = lambda: s._store_obj
    assert s.run("auto_apply", {"action": "start"}) == "Automatic applying is start."
    assert s._store_obj.calls == ["start"]
    s._store = lambda: object()                       # the laptop Pocket can't switch it
    assert "server" in s.run("auto_apply", {"action": "start"})
