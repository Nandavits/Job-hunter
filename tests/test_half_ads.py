"""Adzuna's API gives only the first ~500 characters of an ad. Those jobs were fit-checked, called 'open' and got a CV
from that piece; 9 of 74 sent letters even said the ad was cut off (24 Dec 2026). With an assistant that can open
the page, such a job now waits until the whole ad was read."""
import json

from sqlalchemy import select

from jobhunter.multiuser import adcheck, mcp, schema, tailoring
from jobhunter.multiuser.fitcheck import run_fitcheck, save_ad_text
from jobhunter.multiuser.schema import as_user
from jobhunter.models import is_snippet
from test_multiuser import CONFIG, PROFILE, client, env, job, run_match, save_postings, sign_up  # noqa: F401

PIECE = ("We are looking for a data analyst who builds dashboards with SQL and Python for our finance team. " * 5)[:499] + "…"
FULL = "You build dashboards with SQL and Python for our finance team. Your tasks and your profile are described here. " * 8


class AI:
    """Every ad fits. Counts how often it was asked."""
    calls = 0

    @property
    def messages(self):
        return self

    def create(self, **kw):
        from types import SimpleNamespace as NS
        self.calls += 1
        return NS(content=[NS(type="tool_use", id="1", input={
            "requirements": [{"skill": "SQL", "required": True, "candidate_has": True}],
            "min_years": None, "german_level": "none", "all_required_needed": True})])


class Box:
    def open(self, x): return x
    def seal(self, x): return x


def _setup(client, muse=True, text=PIECE):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        me = conn.execute(select(schema.users.c.id).where(schema.users.c.email == "new@example.com")).scalar()
        conn.execute(schema.profiles.insert().values(user_id=me, profile_yaml=PROFILE, config_yaml=CONFIG))
        conn.execute(schema.secrets_table.insert().values(user_id=me, name="ai_key", value="sealed"))
        if muse:
            conn.execute(schema.mcp_tokens.insert().values(token_hash="h", user_id=me, name="Muse",
                                                           created_at=schema.now(), last_used=schema.now()))
    j = job(1)
    j.description = text
    save_postings(engine, [j], "germany")
    run_match(engine, me)
    return c, engine, me, j


def _row(engine, j):
    with engine.connect() as conn:
        return dict(conn.execute(select(schema.matches).where(schema.matches.c.posting_uid == j.uid)).mappings().one())


def test_what_counts_as_a_piece_of_an_ad():
    assert is_snippet("") and is_snippet("Data Analyst wanted") and is_snippet(PIECE) and is_snippet(PIECE[:-1] + "...")
    assert not is_snippet(FULL) and not is_snippet(FULL + "…") and not is_snippet(PIECE[:-1] + ".")


def test_a_job_with_half_an_ad_waits_for_the_assistant(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["status"] == "new" and row["excluded_reason"].startswith(adcheck.NEEDS_READING) and not row["ai_summary"]
    with engine.connect() as conn:                                # no CV is made from half an ad
        kinds = [t.kind for t in conn.execute(select(schema.tasks)) if t.user_id == me]
    assert "tailor" not in kinds
    user = {"id": me, "daily_tailor_limit": 10, "role": "admin", "name": "Nan"}
    assert "No jobs" in mcp.call_tool(engine, as_user, user, "list_jobs", {"status": "open"})[0].split("\n\n")[0] \
        or j.uid[:10] not in mcp.call_tool(engine, as_user, user, "list_jobs", {"status": "open"})[0]
    assert j.uid[:10] in mcp.call_tool(engine, as_user, user, "list_jobs", {"status": "to_read"})[0]
    text, err = mcp.call_tool(engine, as_user, user, "make_cv", {"job_id": j.uid[:10]})
    assert err and "save_ad_text" in text
    run_fitcheck(engine, Box(), me, client=ai)                     # the next round changes and costs nothing
    assert _row(engine, j)["excluded_reason"].startswith(adcheck.NEEDS_READING) and ai.calls == 1


def test_the_whole_ad_opens_the_job(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    save_ad_text(engine, Box(), me, j.uid, FULL, client=ai)
    row = _row(engine, j)
    assert row["status"] == "new" and not row["excluded_reason"] and row["ai_summary"]
    with engine.connect() as conn:
        assert conn.execute(select(schema.postings.c.description).where(schema.postings.c.uid == j.uid)).scalar() == FULL.strip()
    run_fitcheck(engine, Box(), me, client=ai)
    assert not _row(engine, j)["excluded_reason"]


def test_a_short_ad_that_ends_with_dots_does_not_go_round_in_circles(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    save_ad_text(engine, Box(), me, j.uid, "Whole ad as the assistant saw it: SQL and Python for finance. " * 7 + "And more…", client=ai)
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["status"] == "new" and not row["excluded_reason"] and row["ai_summary"]


def test_without_an_assistant_nothing_changes(client):
    c, engine, me, j = _setup(client, muse=False)
    run_fitcheck(engine, Box(), me, client=AI())
    row = _row(engine, j)
    assert row["status"] == "new" and not row["excluded_reason"] and row["ai_summary"]


def test_the_company_page_is_tried_first(client):
    c, engine, me, j = _setup(client)
    adcheck.check_open(engine, Box(), me, session=object(), client=AI(),
                       lookup=lambda r: {"description": f"{j.title}. Your tasks: dashboards. Requirements: SQL, experience. "
                                                        + FULL})
    row = _row(engine, j)
    assert row["status"] == "new" and not row["excluded_reason"] and row["ai_summary"]


def test_a_failed_company_lookup_leaves_the_reason_clean(client):
    c, engine, me, j = _setup(client)
    adcheck.check_open(engine, Box(), me, session=object(), client=AI(), lookup=lambda r: {})
    assert _row(engine, j)["excluded_reason"].startswith(adcheck.NEEDS_READING)


def test_a_course_is_skipped_without_asking_the_ai(client):
    from test_filters import COURSE_EN
    c, engine, me, j = _setup(client, text=FULL)
    with engine.begin() as conn:
        conn.execute(schema.postings.update().values(description=COURSE_EN))
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["status"] == "skipped" and row["excluded_reason"].startswith("not a job: a training course") and ai.calls == 0


# ---- findings of the independent review, 24 Dec 2026
def _more(engine, me, n):
    js = []
    for i in range(20, 20 + n):
        j = job(i)
        j.description = PIECE.replace("finance", f"finance {i}")
        js.append(j)
    save_postings(engine, js, "germany")
    run_match(engine, me)
    return js


def test_jobs_the_ai_cannot_check_are_not_looked_up_again_and_again(client, monkeypatch):
    from jobhunter.multiuser import fitcheck
    monkeypatch.setattr(fitcheck, "DAILY", 0)                       # today's checks are used up
    monkeypatch.setattr(adcheck.time, "sleep", lambda s: None)
    c, engine, me, j = _setup(client)
    _more(engine, me, 40)
    looked = []
    rounds = [adcheck.check_open(engine, Box(), me, session=object(), client=AI(), lookup=lambda r: looked.append(1) or {})
              for _ in range(4)]
    assert len(looked) == 41 and rounds[-1]["more"] == 0            # each job once, then it is done for today


def test_a_waiting_job_comes_back_when_a_longer_ad_arrives(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    assert _row(engine, j)["excluded_reason"].startswith(adcheck.NEEDS_READING)
    j.description = FULL                                            # the same job from another site, with its whole ad
    save_postings(engine, [j], "germany")
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["ai_summary"] and not row["excluded_reason"] and row["status"] == "new"


def test_a_waiting_job_is_released_when_nobody_reads_any_more(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    with engine.begin() as conn:                                    # the assistant was last used 9 days ago
        conn.execute(schema.mcp_tokens.update().values(last_used=schema.now() - 9 * 86400))
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["ai_summary"] and not row["excluded_reason"] and ai.calls == 1       # the earlier reading is reused


def test_no_automatic_cv_from_a_few_words(client):
    c, engine, me, j = _setup(client, text="Data Analyst wanted. SQL and Python.")
    tailoring.queue_auto_cvs(engine, me)
    with engine.connect() as conn:
        assert not [t for t in conn.execute(select(schema.tasks)) if t.kind == "tailor"]
    assert "whole ad" in tailoring.run_tailor(engine, None, Box(), me, j.uid, auto=True)["skipped"]


def test_pocket_does_not_pass_half_an_ad(client):
    c, engine, me, j = _setup(client)
    run_fitcheck(engine, Box(), me, client=AI(), only=j.uid)        # how the applier checks a job it is about to apply to
    assert _row(engine, j)["excluded_reason"].startswith(adcheck.NEEDS_READING)


def test_a_short_ad_the_assistant_sent_is_not_replaced_by_a_piece(client):
    c, engine, me, j = _setup(client)
    ai = AI()
    run_fitcheck(engine, Box(), me, client=ai)
    short = "This is the whole ad: you build dashboards with SQL and Python for finance. " * 5
    save_ad_text(engine, Box(), me, j.uid, short, client=ai)
    j.description = PIECE
    save_postings(engine, [j], "germany")
    run_fitcheck(engine, Box(), me, client=ai)
    row = _row(engine, j)
    assert row["ai_summary"] and not row["excluded_reason"]


def test_a_user_who_is_not_the_owner_gets_short_ads_on_the_reading_list(client):
    c, engine, me, j = _setup(client, text="Data Analyst wanted. SQL and Python.")
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="user"))
    run_fitcheck(engine, Box(), me, client=AI())
    assert _row(engine, j)["excluded_reason"].startswith(adcheck.NEEDS_READING)
    user = {"id": me, "daily_tailor_limit": 10, "role": "user", "name": "N"}
    assert j.uid[:10] in mcp.call_tool(engine, as_user, user, "list_jobs", {"status": "to_read"})[0]
    save_ad_text(engine, Box(), me, j.uid, FULL, client=AI())
    assert not _row(engine, j)["excluded_reason"] and _row(engine, j)["ai_summary"]
