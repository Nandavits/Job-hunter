"""Who changed a job's status, and when: four jobs showed 'interview' and nobody could say why (19 Dec 2026)."""
import re

from sqlalchemy import select

from jobhunter.multiuser import mcp, schema
from jobhunter.multiuser.schema import as_user
from test_multiuser import CONFIG, PROFILE, client, env, job, run_match, save_postings, sign_up  # noqa: F401


FULL_PROFILE = """personal:
  first_name: Asha
  last_name: Rao
  city: Berlin
default_title: Analytics Engineer
default_summary: Analytics engineer with two years of experience.
experience:
  - title: Data Analyst
    company: Northwind GmbH
    location: Berlin
    dates: Jan 2025 - Present
    bullets:
      - text: Found a data gap across 14 quarters and traced it to the import code.
        tags: [sql, data quality]
      - text: Built 40 dashboards for the finance team.
        tags: [bi]
      - text: Wrote the documentation.
        tags: [docs]
skills:
  Languages: [SQL, Python]
education:
  - degree: M.Sc. Data Science
    school: Example University
    dates: 2022 - 2024
languages: [English (Fluent)]
"""


def _setup(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        me = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=me, profile_yaml=PROFILE, config_yaml=CONFIG))
    j = job(1)
    j.description = "We use SQL, Python and dbt every day. " * 10
    save_postings(engine, [j], "germany")
    run_match(engine, me)
    return c, engine, me, j


def _notes(engine, me, j) -> str:
    with engine.connect() as conn:
        return conn.execute(select(schema.matches.c.notes).where(schema.matches.c.posting_uid == j.uid)).scalar() or ""


def test_the_assistant_changing_a_status_is_recorded_and_shown(client):
    c, engine, me, j = _setup(client)
    user = {"id": me, "daily_tailor_limit": 10, "role": "user", "name": "Nan"}
    text, err = mcp.call_tool(engine, as_user, user, "set_status", {"job_id": j.uid[:10], "status": "applied"})
    assert not err
    text, err = mcp.call_tool(engine, as_user, user, "set_status", {"job_id": j.uid[:10], "status": "interview"})
    assert not err
    lines = [l for l in _notes(engine, me, j).splitlines() if "status:" in l]
    assert len(lines) == 2
    assert re.fullmatch(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\] status: new → applied \(by the assistant\)", lines[0])
    assert lines[1].endswith("status: applied → interview (by the assistant)")
    mcp.call_tool(engine, as_user, user, "set_status", {"job_id": j.uid[:10], "status": "interview"})
    assert len([l for l in _notes(engine, me, j).splitlines() if "status:" in l]) == 2      # no change, no line
    text, _ = mcp.call_tool(engine, as_user, user, "job_details", {"job_id": j.uid[:10]})
    assert "History:" in text and "applied → interview (by the assistant)" in text


def test_a_click_on_the_website_is_recorded(client):
    c, engine, me, j = _setup(client)
    c.post(f"/jobs/{j.uid}/status", data={"status": "applied"})
    assert _notes(engine, me, j).splitlines()[-1].endswith("status: new → applied (by you on the website)")


def test_what_the_email_reader_did_is_shown_in_the_job_details(client):
    c, engine, me, j = _setup(client)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == j.uid).values(
            status="interview", notes="Ad keywords: 3 you have\n[2026-12-18] INTERVIEW invitation: Nanda x flaconi"))
    user = {"id": me, "daily_tailor_limit": 10, "role": "user", "name": "Nan"}
    text, _ = mcp.call_tool(engine, as_user, user, "job_details", {"job_id": j.uid[:10]})
    assert "History:" in text and "[2026-12-18] INTERVIEW invitation: Nanda x flaconi" in text


def test_make_cv_says_so_when_no_cv_will_be_made(client):
    """make_cv answered 'Making the CV...' for a skipped job, but the worker never makes one (21 Dec 2026)."""
    c, engine, me, j = _setup(client)
    with engine.begin() as conn:
        conn.execute(schema.secrets_table.insert().values(user_id=me, name="ai_key", value="sealed"))
    user = {"id": me, "daily_tailor_limit": 10, "role": "user", "name": "Nan"}
    for status, word in (("skipped", "skipped"), ("applied", "applied"), ("rejected", "rejected")):
        with engine.begin() as conn:
            conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == j.uid).values(status=status))
        text, err = mcp.call_tool(engine, as_user, user, "make_cv", {"job_id": j.uid[:10]})
        assert err and "No CV was made" in text and word in text
        with engine.connect() as conn:
            assert conn.execute(select(schema.tasks.c.id).where(schema.tasks.c.kind == "tailor")).first() is None
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == j.uid).values(status="new"))
    text, err = mcp.call_tool(engine, as_user, user, "make_cv", {"job_id": j.uid[:10]})
    assert not err and "Making the CV" in text


def test_my_general_cv_can_be_downloaded_without_a_job_or_an_ai_key(client):
    """With no open job there was no way to see what a CV made from the saved profile looks like (22 Dec 2026)."""
    import io
    import shutil
    from docx import Document
    c, engine, me, j = _setup(client)                       # profile saved, no AI key saved
    with engine.begin() as conn:
        conn.execute(schema.profiles.update().values(profile_yaml=FULL_PROFILE))
    r = c.get("/account/cv?format=docx")
    assert r.status_code == 200 and "wordprocessingml" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"] and ".docx" in r.headers["content-disposition"]
    doc = Document(io.BytesIO(r.content))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Asha Rao" in text and "Analytics Engineer" in text and "Northwind GmbH" in text
    strongest, second, weakest = (text.index("Found a data gap"), text.index("Built 40 dashboards"),
                                  text.index("Wrote the documentation"))
    assert strongest < second < weakest                     # the person's own order: strongest first
    with engine.connect() as conn:                          # nothing was queued, counted or charged
        assert conn.execute(select(schema.tasks.c.id).where(schema.tasks.c.kind == "tailor")).first() is None
        assert conn.execute(select(schema.usage.c.count)).first() is None
    r = c.get("/account/cv")                                # PDF by default, Word when this machine cannot convert
    assert r.status_code == 200
    if shutil.which("soffice") or shutil.which("libreoffice"):
        assert r.headers["content-type"] == "application/pdf" and r.content[:4] == b"%PDF"
    assert 'href="/account/cv"' in c.get("/account").text


def test_general_cv_needs_a_login_and_a_profile(client):
    c, engine, tmp = client
    assert c.get("/account/cv", follow_redirects=False).status_code in (302, 303)       # not signed in
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.profiles.delete())
    r = c.get("/account/cv", follow_redirects=False)
    assert r.status_code == 303 and "profile" in r.headers["location"].lower()


def test_the_assistant_gets_the_general_cv_through_list_documents(client):
    """Muse had no way to get the current CV for a job outside Job Hunter and may keep using an old file."""
    import io
    import re as _re
    from docx import Document
    from fastapi.testclient import TestClient
    c, engine, me, j = _setup(client)
    with engine.begin() as conn:
        conn.execute(schema.profiles.update().values(profile_yaml=FULL_PROFILE))
    muse = _re.search(r"/mcp/([\w-]+)</code>", c.post("/account/mcp", data={"name": "Muse"}).text).group(1)
    bare, head = TestClient(c.app), {"Authorization": f"Bearer {muse}"}
    out = bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "list_documents", "arguments": {}}}).json()
    text = out["result"]["content"][0]["text"]
    assert "General CV" in text and "/mcp/docs/general-cv" in text and "/mcp/docs/general-cv-word" in text
    assert muse not in text and not out["result"]["isError"]
    word = bare.get("/mcp/docs/general-cv-word", headers=head)
    assert word.status_code == 200 and "wordprocessingml" in word.headers["content-type"]
    assert "Found a data gap" in "\n".join(p.text for p in Document(io.BytesIO(word.content)).paragraphs)
    assert bare.get("/mcp/docs/general-cv", headers=head).status_code == 200
    assert bare.get("/mcp/docs/general-cv").status_code == 404                  # no secret: nothing
    assert bare.get("/mcp/docs/general-cv", headers={"Authorization": "Bearer wrong"}).status_code == 404
    with engine.begin() as conn:                                                # no profile: no general CV offered
        conn.execute(schema.profiles.delete())
    out = bare.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "list_documents", "arguments": {}}}).json()
    assert "General CV" not in out["result"]["content"][0]["text"]
    assert bare.get("/mcp/docs/general-cv", headers=head).status_code == 404


def test_setting_applied_again_on_the_website_keeps_the_day_you_applied(client):
    """A job set back from a wrong 'interview' to 'applied' showed today as the day of the application."""
    c, engine, me, j = _setup(client)
    with engine.begin() as conn:
        conn.execute(schema.matches.update().where(schema.matches.c.posting_uid == j.uid).values(
            status="interview", applied_at="2026-12-18"))
    c.post(f"/jobs/{j.uid}/status", data={"status": "applied"})
    with engine.connect() as conn:
        row = conn.execute(schema.matches.select().where(schema.matches.c.posting_uid == j.uid)).mappings().first()
    assert row["status"] == "applied" and row["applied_at"] == "2026-12-18"


def test_replies_look_back_14_days_whatever_the_job_alerts_do(env):  # noqa: F811
    """24 Dec 2026: the alert reader's 'days_back: 2' was used for the answers of companies too, so an answer that was
    not booked within two days was lost for good."""
    from jobhunter.multiuser import replies
    engine, _, box, _ = env
    asked = []
    replies.check(engine, box, "nobody", "me@example.com", "pw", {"days_back": 2, "enabled": True},
                  checker=lambda store, address, password, cfg, seen, skip_senders: asked.append(cfg["days_back"]) or [])
    assert asked == [14]
