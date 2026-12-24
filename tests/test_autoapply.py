"""Pocket's automatic applications, with a real (headless) browser against local job pages."""
import functools
import http.server
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

from jobhunter.multiuser import schema
from tests.test_multiuser import CONFIG, FakeAI, add_user, env, job  # noqa: F401  (env is a fixture)
from jobhunter.multiuser.collect import run_match, save_postings

PAGES = Path(__file__).parent / "autoapply_pages"
PROFILE = """personal:
  first_name: Asha
  last_name: Rao
  email: asha@example.com
  phone: "+49 170 0000000"
  city: Berlin
skills:
  - Python
  - SQL
"""


@pytest.fixture(scope="module")
def site():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(PAGES))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    pw_api = pytest.importorskip("playwright.sync_api")
    pw = pw_api.sync_playwright().start()
    try:
        b = pw.chromium.launch(headless=True)
    except Exception as exc:                                    # no browser installed here
        pw.stop()
        pytest.skip(f"no Chromium: {exc}")
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def quiet_ai(monkeypatch):
    """The form filler's AI helpers would call the real API: here they know nothing extra."""
    from jobhunter import apply_agent, autofill, formfill_ai
    monkeypatch.setattr(autofill, "claude_answer", lambda *a, **k: "")
    monkeypatch.setattr(autofill, "claude_choose", lambda *a, **k: "")
    monkeypatch.setattr(formfill_ai, "ai_values", lambda *a, **k: {})
    monkeypatch.setattr(apply_agent, "run", lambda *a, **k: [])


def fake_tailor(engine, files, box, user_id, posting_uid, **kw):
    key = f"users/{user_id}/docs/{posting_uid}/CV_Asha_Rao.pdf"
    files.put(key, b"%PDF-1.4 tailored cv")
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == posting_uid)
                     .values(cv_key=key, letter_key="", status="prepared"))
    return {"cv": key}


def make_owner(engine, uid):
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == uid).values(role="admin"))


def setup_user(engine, box, site, pages, autoapply=True):
    a = add_user(engine, "asha@example.com", profile=PROFILE, config=CONFIG + "  max_years_experience: 2\n")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(autoapply=autoapply, role="admin"))
    jobs = []
    for n, page in pages:
        j = job(n, title="Data Engineer", desc="LinkedIn snippet.")      # only a snippet: the ad is read on the page
        j.url = f"{site}/{page}" if page.endswith(".html") else page
        jobs.append(j)
    save_postings(engine, jobs, "germany")
    run_match(engine, a)
    return a, jobs


def outcomes(engine, a):
    with engine.connect() as conn:
        return {r.posting_uid: (r.outcome, r.detail) for r in conn.execute(
            select(schema.apply_log).where(schema.apply_log.c.user_id == a))}


def test_jako_applies_only_where_it_may(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    made = []
    monkeypatch.setattr(tailoring, "run_tailor", lambda *a, **k: made.append(a[4]) or fake_tailor(*a, **k))
    a, jobs = setup_user(engine, box, site, [
        (2, "job_ok.html"), (4, "job_pool.html"), (5, "job_captcha.html"), (6, "job_login.html"),
        (3, "job_years.html"), (7, "https://www.linkedin.com/jobs/view/123")])
    mails = []
    result = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                     mail=lambda to, subject, body: mails.append((to, subject, body)),
                                     lookup=lambda row: None)
    got = outcomes(engine, a)
    uid = {n: j.uid for n, j in zip([2, 4, 5, 6, 3, 7], jobs)}
    assert got[uid[2]][0] == "applied" and "agreed" in got[uid[2]][1]              # privacy box ticked, sent
    assert got[uid[4]] == ("blocked", got[uid[4]][1]) and "talent pool" in got[uid[4]][1]   # never a talent pool
    assert got[uid[5]][0] == "blocked" and "CAPTCHA" in got[uid[5]][1]
    assert got[uid[6]][0] == "blocked" and "needs your login for 127.0.0.1" in got[uid[6]][1]   # asked once
    assert got[uid[3]][0] == "skipped" and "5+ years" in got[uid[3]][1]              # fit check from the full ad
    assert got[uid[7]][0] == "blocked" and "needs your login for linkedin.com" in got[uid[7]][1]  # no LinkedIn login
    assert uid[3] not in made                                                        # no CV for a job that does not fit
    with engine.connect() as conn:
        st = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)
                               .where(schema.matches.c.user_id == a)).all())
        shot = conn.execute(select(schema.apply_log.c.shot_key).where(schema.apply_log.c.posting_uid == uid[2])).scalar()
    assert st[uid[2]] == "applied" and st[uid[4]] != "applied" and st[uid[3]] == "skipped"
    assert shot and files.get(shot)[:4] == b"\x89PNG"                               # proof of the confirmation page
    assert result["applied"] == 1 and result["blocked"] == 4 and result["skipped"] == 1
    assert mails and "Applied (confirmed by the site) (1)" in mails[0][2] and "talent pool" in mails[0][2]
    assert "Pocket needs a login for: 127.0.0.1, linkedin.com" in mails[0][2]
    again = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                    lookup=lambda row: None)
    assert sum(again.values()) == 0                                                  # nothing is tried twice


def test_jako_does_nothing_when_switched_off(env, site, browser, quiet_ai):
    from jobhunter.multiuser import autoapply
    engine, files, box, _ = env
    a, _ = setup_user(engine, box, site, [(2, "job_ok.html")], autoapply=False)
    assert autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI()) == \
        {"skipped": "automatic applying is off"}
    assert outcomes(engine, a) == {}


def test_run_times_and_queue(env):
    from datetime import datetime
    from jobhunter.multiuser import autoapply
    engine, files, box, _ = env
    assert autoapply.apply_due(datetime(2026, 12, 14, 8, 3)) and autoapply.apply_due(datetime(2026, 12, 14, 8, 45))
    assert not autoapply.apply_due(datetime(2026, 12, 14, 10, 1))
    on = add_user(engine, "on@example.com")
    add_user(engine, "off@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == on).values(autoapply=True, role="admin"))
        conn.execute(schema.users.update().where(schema.users.c.email == "off@example.com").values(autoapply=True))
    assert autoapply.schedule_autoapply(engine) == 1 and autoapply.schedule_autoapply(engine) == 0   # once per slot


def test_only_the_apply_worker_takes_application_runs(env):
    from jobhunter.multiuser import queue
    engine, files, box, _ = env
    a = add_user(engine, "x@example.com")
    with engine.begin() as conn:
        queue.enqueue(conn, "autoapply", {}, a, priority=1)
    assert queue.claim(engine, "general", None) is None                  # no browser there
    assert queue.claim(engine, "cv", ["tailor"]) is None
    assert queue.claim(engine, "applier", ["autoapply"])["kind"] == "autoapply"


def test_profile_switch_and_applications_page(env, site, browser, quiet_ai, monkeypatch):
    """Switch on from Profile, see the results with proof; another person never sees them."""
    import re as _re
    from fastapi.testclient import TestClient
    from jobhunter.multiuser import autoapply, tailoring
    from jobhunter.multiuser.api import create_app
    engine, files, box, tmp = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(2, "job_ok.html")], autoapply=False)
    app = create_app(engine=engine, files=files, box=box)
    c = TestClient(app)
    c.headers["origin"] = "http://testserver"
    c.post("/login", data={"email": "asha@example.com", "password": "correct horse 42"})
    assert "Switch on" in c.get("/account").text
    c.post("/account/autoapply", data={"on": "1"})
    assert "✅ On" in c.get("/account").text
    autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                            lookup=lambda row: None)
    pg = c.get("/applications").text
    assert "✅ Applied" in pg and "Data Engineer – Acme 2" in pg and "Today: <b>1</b> applied" in pg
    proof = _re.search(r'/applications/proof/(\d+)', pg).group(0)
    assert c.get(proof).content[:4] == b"\x89PNG"
    other = add_user(engine, "other@example.com")
    c2 = TestClient(app)
    c2.headers["origin"] = "http://testserver"
    c2.post("/login", data={"email": "other@example.com", "password": "correct horse 42"})
    for path in ("/applications", proof, "/logins"):                     # Pocket is only the owner's
        assert c2.get(path, follow_redirects=False).status_code == 303
    profile = c2.get("/account").text
    for hidden in ("Applied by Pocket", "Pocket applies for me", "Telegram reports", "WhatsApp reports", "Logins for Pocket"):
        assert hidden not in profile
    c2.post("/account/autoapply", data={"on": "1"})
    with engine.connect() as conn:
        assert not conn.execute(select(schema.users.c.autoapply).where(schema.users.c.id == other)).scalar()
    c.post("/account/autoapply", data={"on": ""})
    assert "Switch on" in c.get("/account").text
    assert other


def test_a_linkedin_job_is_applied_on_the_company_site(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(2, "https://www.linkedin.com/jobs/view/999")])
    asked = []

    def lookup(row):
        asked.append(row["company"])
        return {"url": f"{site}/job_ok.html", "description": "Acme 2 needs Python and SQL, one year is fine. " * 10,
                "ats": "greenhouse"}
    result = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                     lookup=lookup)
    assert asked == ["Acme 2"] and result["applied"] == 1
    got = outcomes(engine, a)
    assert list(got.values())[0][0] == "applied"


def test_company_page_finds_the_same_job_on_the_board(monkeypatch):
    from jobhunter.models import Job
    from jobhunter.collectors import ats
    from jobhunter.multiuser.autoapply import company_page
    board = [Job(source="greenhouse", external_id="1", company="Ströer", title="Senior Data Engineer (m/w/d)",
                 url="https://boards.greenhouse.io/stroeer/jobs/1", location="Köln", description="x"),
             Job(source="greenhouse", external_id="2", company="Ströer", title="Performance Analyst (Redaktion / SEO) (all genders)",
                 url="https://boards.greenhouse.io/stroeer/jobs/2", location="Berlin", description="full ad " * 50)]
    monkeypatch.setitem(ats.FETCHERS, "greenhouse", lambda session, company: board)
    known = {"x": {"name": "Ströer Publishing Hub", "ats": "greenhouse", "slug": "stroeer"}}
    found = company_page(None, "Ströer Publishing Hub is hiring for a Performance Analyst (Redaktion / SEO) (m/w/d) "
                               "role. This is based on your alert", "Performance Analyst (Ströer Publishing Hub)",
                         "Berlin", known=known)
    assert found and found["url"].endswith("/jobs/2")
    assert company_page(None, "Data Scientist", "Ströer Publishing Hub", "Berlin", known=known) is None


def test_a_test_run_fills_but_never_sends(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(2, "job_ok.html")], autoapply=False)     # works while switched off
    r = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                lookup=lambda row: None, submit=False)
    assert r["test"] == 1 and r["applied"] == 0
    with engine.connect() as conn:
        st = conn.execute(select(schema.matches.c.status).where(schema.matches.c.user_id == a)).scalar()
    assert st != "applied"
    with engine.begin() as conn:                                     # switched on: the real run sends it
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(autoapply=True))
    real = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                   lookup=lambda row: None)
    assert real["applied"] == 1


def test_test_run_findings_do_not_stop_real_runs(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(6, "job_login.html")], autoapply=True)
    autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                            lookup=lambda row: None, submit=False)
    assert list(outcomes(engine, a).values())[0][0] == "test-blocked"
    real = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                   lookup=lambda row: None)
    assert real["blocked"] == 1                                          # tried for real despite the test


def test_jako_signs_in_with_the_saved_login_once(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, sitelogins, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(8, "job_signin.html")])
    sitelogins.save(engine, box, a, site, "asha@example.com", "wrong-one")
    r = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                lookup=lambda row: None)
    assert r["blocked"] == 1 and "check the saved login" in list(outcomes(engine, a).values())[0][1]
    with engine.begin() as conn:                                       # she fixes the password; try again
        conn.execute(schema.apply_log.delete())
    sitelogins.save(engine, box, a, site, "asha@example.com", "s3cret")
    r = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                lookup=lambda row: None)
    assert r["applied"] == 1
    with engine.connect() as conn:                                     # the password is never stored readable
        raw = " ".join(v for (v,) in conn.execute(select(schema.secrets_table.c.value)))
        listed = sitelogins.saved(conn, box, a)
    assert "s3cret" not in raw and listed == [{"site": "127.0.0.1", "username": "as…@example.com"}]


def test_linkedin_easy_apply_steps_and_never_follows(env, site, browser, quiet_ai, monkeypatch):
    import re as _re
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    monkeypatch.setattr(autoapply, "LINKEDIN_JOB", _re.compile(r"http://127\.0\.0\.1:\d+/li_job\.html"))
    monkeypatch.setattr(autoapply, "ensure_linkedin", lambda context, page, creds: "")   # signed in
    a, jobs = setup_user(engine, box, site, [(9, "li_job.html")])
    monkeypatch.setattr(autoapply, "JOB_BOARDS", _re.compile(r"li_job"))                 # treat it as LinkedIn
    shots = []
    real = autoapply.linkedin_apply

    def spy(page, *a, **k):
        out = real(page, *a, **k)
        shots.append(page.inner_text("body"))
        return out
    monkeypatch.setattr(autoapply, "linkedin_apply", spy)
    r = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                lookup=lambda row: None)
    assert r["applied"] == 1, outcomes(engine, a)
    assert "follow=false" in shots[0]                                   # the Follow box was unticked


def test_logins_page_asks_once_and_never_shows_the_password(env):
    from fastapi.testclient import TestClient
    from jobhunter.multiuser.api import create_app
    from jobhunter.multiuser import autoapply
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    autoapply._log(engine, a, "p1", "blocked", "needs your login for jobs.acme.com (add it on the Logins page)")
    autoapply._log(engine, a, "p2", "blocked", "needs your login for jobs.acme.com (add it on the Logins page)")
    c = TestClient(create_app(engine=engine, files=files, box=box))
    c.headers["origin"] = "http://testserver"
    c.post("/login", data={"email": "asha@example.com", "password": "correct horse 42"})
    pg = c.get("/logins").text
    assert "Pocket needs these" in pg and "jobs.acme.com" in pg and "stopped 2 application(s)" in pg
    r = c.post("/logins", data={"site": "jobs.acme.com", "username": "asha@example.com", "password": "Very$ecret1"},
               follow_redirects=False)
    assert r.status_code == 303
    pg = c.get("/logins").text
    assert "Pocket needs these" not in pg and "as…@example.com" in pg and "Very$ecret1" not in pg
    c.post("/logins/delete", data={"site": "jobs.acme.com"})
    assert "None yet" in c.get("/logins").text


def test_whatsapp_report_through_callmebot(env):
    import json as _json
    from jobhunter.multiuser import autoapply
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    assert autoapply.whatsapp(engine, box, a, "hi") is False                       # not set up: nothing sent
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="callmebot", hint="+49…12",
                                                          value=box.seal(_json.dumps({"phone": "+4915112", "apikey": "123"}))))
    sent = []

    class Http:
        @staticmethod
        def get(url, params, timeout):
            sent.append((url, params))
            return type("R", (), {"status_code": 200})()
    text = autoapply.short_report({"applied": 3, "blocked": 2, "skipped": 1}, ["linkedin.com"], "https://jh.example")
    assert autoapply.whatsapp(engine, box, a, text, http=Http) is True
    assert sent[0][1]["phone"] == "+4915112" and "applied 3" in sent[0][1]["text"] and \
        "linkedin.com" in sent[0][1]["text"] and "https://jh.example/applications" in sent[0][1]["text"]


def test_telegram_setup_finds_the_chat_and_reports(env, monkeypatch):
    from fastapi.testclient import TestClient
    from jobhunter.multiuser import autoapply
    from jobhunter.multiuser.api import create_app
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    calls = []

    class Resp:
        def __init__(self, data):
            self.data, self.status_code = data, 200

        def json(self):
            return self.data

    class Http:
        @staticmethod
        def get(url, params=None, timeout=0):
            calls.append(("get", url))
            return Resp({"ok": True, "result": [{"message": {"chat": {"id": 4242, "type": "private"}, "text": "hi"}}]})

        @staticmethod
        def post(url, data=None, timeout=0):
            calls.append(("post", url, data))
            return Resp({"ok": True})
    import requests
    monkeypatch.setattr(requests, "get", Http.get)
    monkeypatch.setattr(requests, "post", Http.post)
    c = TestClient(create_app(engine=engine, files=files, box=box))
    c.headers["origin"] = "http://testserver"
    c.post("/login", data={"email": "asha@example.com", "password": "correct horse 42"})
    assert "err=" in c.post("/account/telegram", data={"token": "nonsense"}, follow_redirects=False).headers["location"]
    token = "123456789:" + "A" * 35
    c.post("/account/telegram", data={"token": token})
    assert "Find my chat" in c.get("/account").text
    r = c.post("/account/telegram/find", follow_redirects=False)
    assert "Connected" in __import__("urllib.parse").parse.unquote(r.headers["location"])
    assert calls[-1][2]["chat_id"] == "4242" and token in calls[-1][1]
    assert "✅ connected" in c.get("/account").text and token not in c.get("/account").text
    assert autoapply.notify(engine, box, a, "Pocket: applied 2") == ["telegram"]


def test_a_grey_send_button_reports_the_missing_answers(env, site, browser, quiet_ai, monkeypatch):
    from jobhunter.multiuser import autoapply, tailoring
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(2, "job_personio.html")])   # (the fake AI fails "Acme 1…")
    r = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                lookup=lambda row: None)
    detail = list(outcomes(engine, a).values())[0][1]
    assert r["blocked"] == 1 and detail.startswith("needs your answer:") and "Expected salary" in detail, (r, detail)


# ------------------------------------------------------------------ one record for Pocket and Muse
def test_no_duplicate_when_you_or_muse_already_applied(env, site, browser, quiet_ai, monkeypatch):
    """A repost of a role you (or Muse) already applied to is skipped; Muse is told not to apply while Pocket works."""
    from jobhunter.multiuser import autoapply, mcp, tailoring
    from jobhunter.multiuser.schema import as_user
    engine, files, box, _ = env
    monkeypatch.setattr(tailoring, "run_tailor", fake_tailor)
    a, jobs = setup_user(engine, box, site, [(2, "job_ok.html")])
    muse = job(9, title="Junior Data Engineer (m/w/d)")
    muse.company = "Acme 2 GmbH"                                  # same role, another board, recorded by Muse
    save_postings(engine, [muse], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == muse.uid)
                     .values(status="applied", applied_at="2026-12-10"))
    result = autoapply.run_autoapply(engine, files, box, a, browser=browser, client=FakeAI(), pause=lambda: None,
                                     lookup=lambda row: None)
    got = outcomes(engine, a)
    assert got[jobs[0].uid][0] == "skipped" and "already applied" in got[jobs[0].uid][1]
    assert result["applied"] == 0
    user = {"id": a, "daily_tailor_limit": 10}
    text, err = mcp.call_tool(engine, as_user, user, "job_details", {"job_id": jobs[0].uid[:10]})
    assert not err and "Do NOT apply" in text
    autoapply._mark_working(engine, a, jobs[0].uid)                # Pocket is filling the form right now
    with engine.connect() as conn:
        assert autoapply.applying_now(conn, a, jobs[0].uid)
    text, _ = mcp.call_tool(engine, as_user, user, "job_details", {"job_id": jobs[0].uid[:10]})
    assert "Pocket is applying to this now" in text
    autoapply._done_working(engine, a, jobs[0].uid)
    text, err = mcp.call_tool(engine, as_user, user, "add_application", {"company": "Acme 2", "title": "Data Engineer"})
    assert not err and "no duplicate" in text                       # Muse can't record it twice
    assert "working" not in autoapply.counts_today(engine, a)


def test_form_answers_are_kept_once_and_waiting_jobs_are_retried(env):
    import time as _t
    from jobhunter.multiuser import autoapply, formanswers, mcp
    from jobhunter.multiuser.schema import as_user
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    run = {"notice period": {"question": "Notice period *", "answer": "", "options": [], "jobs": ["Acme 1 - BI"]},
           "how did you hear about us": {"question": "How did you hear about us?", "answer": "",
                                         "options": ["LinkedIn", "Website", "Friend"], "jobs": []}}
    import json as _json
    formanswers.merge_run(files, a, _json.dumps(run).encode())
    assert [e["question"] for e in formanswers.pending(files, a)] == ["Notice period *", "How did you hear about us?"]
    assert "Saved" in formanswers.answer(files, a, "2", "linkedin")            # by number; the site's own wording
    assert formanswers.load(files, a)["how did you hear about us"]["answer"] == "LinkedIn"
    run["notice period"]["jobs"] = ["Beta - Analyst"]                         # a run that ended later: mine stays
    formanswers.answer(files, a, "notice period", "1 month")
    formanswers.merge_run(files, a, _json.dumps(run).encode())
    e = formanswers.load(files, a)["notice period"]
    assert e["answer"] == "1 month" and "Beta - Analyst" in e["jobs"] and not formanswers.pending(files, a)
    # a job that stopped only for a question is tried again once the answer is saved after that stop
    save_postings(engine, [job(5)], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.apply_log.insert().values(user_id=a, posting_uid=job(5).uid, at=_t.time() - 60,
                                                      outcome="blocked", detail="needs your answer: Notice period",
                                                      url="", shot_key=""))
    assert job(5).uid not in [r["posting_uid"] for r in autoapply.candidates(engine, a, answered_at=0)]
    assert job(5).uid in [r["posting_uid"] for r in autoapply.candidates(engine, a,
                                                                         answered_at=formanswers.last_answered(files, a))]
    mcp._FILES["store"] = files                                                # Muse sees and saves the same answers
    user = {"id": a}
    text, _ = mcp.call_tool(engine, as_user, user, "form_answers", {})
    assert "Notice period" in text and "1 month" in text
    text, err = mcp.call_tool(engine, as_user, user, "save_form_answer", {"question": "Earliest start date",
                                                                        "answer": "1 February 2027"})
    assert not err and formanswers.load(files, a)["earliest start date"]["answer"] == "1 February 2027"


def test_questions_page_is_only_for_pocket_owner(env):
    from fastapi.testclient import TestClient
    from jobhunter.multiuser import formanswers
    from jobhunter.multiuser.api import create_app
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    formanswers.merge_run(files, a, b'{"salary": {"question": "Salary expectation", "answer": "", "options": [], "jobs": []}}')
    app = create_app(engine=engine, files=files, box=box)
    c = TestClient(app)
    c.headers["origin"] = "http://testserver"
    c.post("/login", data={"email": "asha@example.com", "password": "correct horse 42"})
    assert "Salary expectation" in c.get("/questions").text
    c.post("/questions", data={"question": "Salary expectation", "answer": "50.000 EUR"})
    assert formanswers.load(files, a)["salary"]["answer"] == "50.000 EUR"
    add_user(engine, "other@example.com")
    c2 = TestClient(app)
    c2.headers["origin"] = "http://testserver"
    c2.post("/login", data={"email": "other@example.com", "password": "correct horse 42"})
    assert c2.get("/questions", follow_redirects=False).status_code == 303


def test_replies_update_the_job_and_notify(env):
    from jobhunter.multiuser import replies
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    save_postings(engine, [job(3)], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == job(3).uid)
                     .values(status="applied", applied_at="2026-12-01"))

    def fake_checker(store, address, password, cfg, seen_file, skip_senders=()):
        j = next(x for x in store.list() if x["company"] == "Acme 3")
        from jobhunter.inbox import apply_reply
        seen_file.write_text('{"version": 0, "ids": ["<m1>"]}')
        return [f"Acme 3: {apply_reply(store, j, 'interview', 'Invitation to an interview', __import__("datetime").date.today().isoformat())}"]

    told = []
    out = replies.check(engine, box, a, "me@gmail.com", "pw", {}, checker=fake_checker, tell=told.append)
    with engine.connect() as conn:
        st = conn.execute(select(schema.matches.c.status).where(schema.matches.c.posting_uid == job(3).uid)).scalar()
    assert st == "interview" and out and told and "Interview invite" in told[0] and "Acme 3" in told[0]
    assert b"<m1>" in replies._seen_load(engine, box, a)                 # read emails are remembered (sealed)


def test_questions_from_earlier_reports_are_picked_up(env):
    from jobhunter.multiuser import autoapply, formanswers
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    save_postings(engine, [job(4)], "germany")
    autoapply._log(engine, a, job(4).uid, "blocked", "needs your answer: Gehaltsvorstellung * | Kündigungsfrist")
    assert formanswers.backfill_from_log(engine, files, a) == 2
    qs = {e["question"]: e for e in formanswers.pending(files, a)}
    assert set(qs) == {"Gehaltsvorstellung", "Kündigungsfrist"} and qs["Kündigungsfrist"]["jobs"] == ["Acme 4 - Data Engineer"]
    assert formanswers.backfill_from_log(engine, files, a) == 0                   # once


def test_open_jobs_are_read_checked_and_deduplicated(env):
    """Before a job counts as Open: duplicates go, the ad is read (or looked up), unreadable ones wait."""
    from jobhunter.multiuser import adcheck
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    snip = "Snippet only."
    one = job(1, title="Data Engineer", desc=snip)
    twin = job(2, title="Junior Data Engineer (m/w/d)", desc="We use Python and SQL every day. " * 12)
    twin.company = "Acme 1 GmbH"                                   # the same role on another site, with the full ad
    lookup_me = job(3, title="Cloud Data Engineer", desc=snip)
    nothing = job(4, title="Big Data Engineer", desc=snip)
    done = job(5, title="Data Engineer")
    again = job(6, title="Junior Data Engineer (m/w/d)", desc=snip)
    again.company = "Acme 5 SE"                                    # a repost of a job you applied to
    save_postings(engine, [one, twin, lookup_me, nothing, done, again], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == done.uid)
                     .values(status="applied", applied_at="2026-12-10"))
    saved = []
    out = adcheck.check_open(engine, box, a, session=object(),
                             lookup=lambda r: {"description": "Cloud Data Engineer at Acme 3. Your tasks: build pipelines. "
                                                              "Requirements: experience with Python and SQL, a degree. "
                                                              "Your profile: you have knowledge of dbt. " * 4}
                             if r["company"] == "Acme 3" else None,
                             save=lambda uid, text: saved.append(uid))
    with engine.connect() as conn:
        st = {r.posting_uid: (r.status, r.excluded_reason) for r in conn.execute(
            select(schema.matches.c.posting_uid, schema.matches.c.status, schema.matches.c.excluded_reason)
            .where(schema.matches.c.user_id == a))}
    assert st[one.uid][0] == "skipped" and "same job as" in st[one.uid][1]       # the copy with the full ad stays
    assert st[twin.uid][0] == "new"
    assert st[again.uid][0] == "skipped" and "already applied" in st[again.uid][1]
    assert saved == [lookup_me.uid] and out["ads_read"] == 1                     # found on the company's site
    assert st[nothing.uid][0] == "new" and st[nothing.uid][1].startswith(adcheck.UNREADABLE)
    assert adcheck.tried_recently(st[nothing.uid][1]) and out["duplicates"] == 2 and out["not_readable"] == 1
    again_out = adcheck.check_open(engine, box, a, session=object(), lookup=lambda r: None, save=saved.append)
    assert again_out["not_readable"] == 1        # only the job whose ad the fake never stored: the unreadable one waits


def test_search_pages_are_never_taken_for_the_ad(env):
    """A job-alert link that lands on a search list or an empty page: not the ad. A job checked from such a page
    is put back under 'Not checked yet'."""
    from jobhunter.models import looks_like_ad
    from jobhunter.multiuser import adcheck
    listing = ("Stellenmarkt Jobs 26.124 Jobs " + "Expert Architect (w/m/d) Bundesagentur für Arbeit Job melden " * 8 +
               "Sachbearbeiter (m/w/d) Lübeck Schnellbewerbung Job melden")
    empty = ("No result found :( Hey Nanda, we couldn't find any matching opportunities based on your search. " * 4)
    real = ("Junior Data Scientist (m/w/d). Your tasks: build models. Requirements: Python, SQL, statistics. "
            "Your profile: a degree in data science and first experience with machine learning. " * 3)
    assert not looks_like_ad(listing, "Junior Data Scientist") and not looks_like_ad(empty, "Data Analyst")
    assert looks_like_ad(real, "Junior Data Scientist (m/w/d)")
    assert not looks_like_ad(real, "Payroll Clerk")                           # it must be about THIS role
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    j = job(7, title="Data Engineer", desc="We use Python and SQL every day. " * 12)
    save_postings(engine, [j], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.postings.update().where(schema.postings.c.uid == j.uid).values(description=listing))
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == j.uid).values(
            ai_summary="You have: none of the required skills · All required skills: yes · Years not stated (AI check)"))
    assert adcheck.repair_bad_reads(engine, a) == 1
    with engine.connect() as conn:
        assert conn.execute(select(schema.postings.c.description).where(schema.postings.c.uid == j.uid)).scalar() == ""


def test_a_check_without_requirements_never_passes():
    from jobhunter.aicheck import verdict
    v = verdict({"requirements": [], "min_years": None, "german_level": "none"}, {"max_years_experience": 2})
    assert v["skip"].startswith("AI check: no requirements found")


def test_pocket_reads_ads_that_plain_reading_could_not(env, site, browser):
    """You never open anything: Pocket's browser reads the ad; a CAPTCHA page is left alone and the job skipped."""
    from jobhunter.multiuser import adcheck
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    ok, wall = job(8, title="Data Engineer", desc="Snippet."), job(9, title="Data Engineer", desc="Snippet.")
    ok.url, wall.url = f"{site}/job_read.html", f"{site}/job_captcha.html"
    save_postings(engine, [ok, wall], "germany")
    run_match(engine, a)
    saved = []
    out = adcheck.read_with_browser(engine, box, a, browser=browser, save=lambda uid, text: saved.append((uid, text)),
                                    pause=lambda: None)
    assert [u for u, _ in saved] == [ok.uid] and "Requirements" in saved[0][1] and out["read"] == 1
    with engine.connect() as conn:
        st, why = conn.execute(select(schema.matches.c.status, schema.matches.c.excluded_reason)
                               .where(schema.matches.c.posting_uid == wall.uid)).first()
    assert st == "new" and why.startswith(adcheck.NEEDS_READING) and "CAPTCHA" in why   # waits for Muse
    again = adcheck.read_with_browser(engine, box, a, browser=browser, save=lambda uid, text: None, pause=lambda: None)
    assert again["for_muse"] == 0                               # not tried again: it is on Muse's list


def test_an_unclear_reply_tells_you_to_look_and_keeps_the_status(env):
    from jobhunter.multiuser import replies
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    save_postings(engine, [job(3)], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == job(3).uid)
                     .values(status="applied", applied_at="2026-12-01"))

    def fake_checker(store, address, password, cfg, seen_file, skip_senders=()):
        from jobhunter.inbox import apply_reply
        j = next(x for x in store.list() if x["company"] == "Acme 3")
        apply_reply(store, j, "received", "Thank you", "2026-12-13")
        return [apply_reply(store, j, "maybe", "Your application at Acme", __import__("datetime").date.today().isoformat())]

    told = []
    replies.check(engine, box, a, "me@gmail.com", "pw", {}, checker=fake_checker, tell=told.append)
    with engine.connect() as conn:
        row = conn.execute(select(schema.matches).where(schema.matches.c.posting_uid == job(3).uid)).mappings().one()
    assert row["status"] == "applied" and "possible invitation" in row["notes"]
    assert len(told) == 1 and "Acme 3" in told[0] and "check your Gmail" in told[0] and "Interview invite" not in told[0]


def test_old_emails_read_again_correct_the_status_without_a_message(env):
    """After a rule change two weeks of email are read again: 15 late 'Rejection from ...' messages would be noise."""
    from jobhunter.multiuser import replies
    engine, files, box, _ = env
    a = add_user(engine, "asha@example.com")
    make_owner(engine, a)
    save_postings(engine, [job(3)], "germany")
    run_match(engine, a)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == job(3).uid)
                     .values(status="applied", applied_at="2026-12-01"))

    def fake_checker(store, address, password, cfg, seen_file, skip_senders=()):
        from jobhunter.inbox import apply_reply
        return [apply_reply(store, store.list()[0], "rejected", "Your application", "2025-01-02")]

    told = []
    replies.check(engine, box, a, "me@gmail.com", "pw", {}, checker=fake_checker, tell=told.append)
    with engine.connect() as conn:
        st = conn.execute(select(schema.matches.c.status).where(schema.matches.c.posting_uid == job(3).uid)).scalar()
    assert st == "rejected" and told == []
