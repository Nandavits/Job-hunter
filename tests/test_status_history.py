"""Who changed a job's status, and when: four jobs showed 'interview' and nobody could say why (19 Dec 2026)."""
import re

from sqlalchemy import select

from jobhunter.multiuser import mcp, schema
from jobhunter.multiuser.schema import as_user
from test_multiuser import CONFIG, PROFILE, client, env, job, run_match, save_postings, sign_up  # noqa: F401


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
