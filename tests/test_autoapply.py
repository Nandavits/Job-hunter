"""Jako's automatic applications, with a real (headless) browser against local job pages."""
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


def setup_user(engine, box, site, pages, autoapply=True):
    a = add_user(engine, "asha@example.com", profile=PROFILE, config=CONFIG + "  max_years_experience: 2\n")
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=a, name="ai_key", value=box.seal("k" * 30), hint=""))
        conn.execute(schema.users.update().where(schema.users.c.id == a).values(autoapply=autoapply))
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
    assert got[uid[6]][0] == "blocked" and "sign-in" in got[uid[6]][1]
    assert got[uid[3]][0] == "skipped" and "5+ years" in got[uid[3]][1]              # fit check from the full ad
    assert got[uid[7]][0] == "blocked" and "company's own careers page" in got[uid[7]][1]   # LinkedIn never opened
    assert uid[3] not in made                                                        # no CV for a job that does not fit
    with engine.connect() as conn:
        st = dict(conn.execute(select(schema.matches.c.posting_uid, schema.matches.c.status)
                               .where(schema.matches.c.user_id == a)).all())
        shot = conn.execute(select(schema.apply_log.c.shot_key).where(schema.apply_log.c.posting_uid == uid[2])).scalar()
    assert st[uid[2]] == "applied" and st[uid[4]] != "applied" and st[uid[3]] == "skipped"
    assert shot and files.get(shot)[:4] == b"\x89PNG"                               # proof of the confirmation page
    assert result["applied"] == 1 and result["blocked"] == 4 and result["skipped"] == 1
    assert mails and "Applied (confirmed by the site) (1)" in mails[0][2] and "talent pool" in mails[0][2]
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
    assert autoapply.apply_due(datetime(2026, 12, 14, 8, 3)) and not autoapply.apply_due(datetime(2026, 12, 14, 8, 30))
    assert not autoapply.apply_due(datetime(2026, 12, 14, 10, 1))
    on = add_user(engine, "on@example.com")
    add_user(engine, "off@example.com")
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.id == on).values(autoapply=True))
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
    assert "Acme 2" not in c2.get("/applications").text and c2.get(proof).status_code == 404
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
