"""Notes for the user that the assistant (Muse) relays from the connector's answers."""
import pytest

from jobhunter.multiuser import notes, schema
from test_multiuser import add_user, client, env, sign_up  # noqa: F401  (fixtures)


@pytest.fixture()
def two(env):
    engine = env[0]
    return engine, add_user(engine, "a@example.com"), add_user(engine, "b@example.com")


def test_leave_open_answer(two):
    engine, a, _ = two
    with engine.begin() as conn:
        nid = notes.leave(conn, a, "Install the fix")
        assert isinstance(nid, int)
        assert [(n["id"], n["text"]) for n in notes.open_notes(conn, a)] == [(nid, "Install the fix")]
        assert notes.answer(conn, a, nid, "ok") is True
        assert notes.open_notes(conn, a) == []
        assert notes.recent(conn, a)[0]["answer"] == "ok" and notes.recent(conn, a)[0]["answered_at"]
        assert notes.answer(conn, a, nid, "again") is False
        assert notes.recent(conn, a)[0]["answer"] == "ok"


def test_limits(two):
    engine, a, _ = two
    with engine.begin() as conn:
        assert notes.leave(conn, a, "") is None and notes.leave(conn, a, "   ") is None
        first = notes.leave(conn, a, "x" * 501)
        assert len(notes.open_notes(conn, a)[0]["text"]) == 500
        assert notes.leave(conn, a, "two") and notes.leave(conn, a, "three")
        assert notes.leave(conn, a, "four") is None and len(notes.open_notes(conn, a)) == 3
        assert notes.answer(conn, a, first, "y" * 1001) is True
        assert len(notes.recent(conn, a, limit=10)[-1]["answer"]) == 1000
        assert notes.leave(conn, a, "four") is not None             # an answered note frees a place


def test_other_user_cannot_see_or_answer(two):
    engine, a, b = two
    with engine.begin() as conn:
        nid = notes.leave(conn, a, "only for A")
        assert notes.open_notes(conn, b) == [] and notes.recent(conn, b) == []
        assert notes.answer(conn, b, nid, "hacked") is False and notes.dismiss(conn, b, nid) is False
        assert notes.banner(conn, b, "B") == ""
        assert len(notes.open_notes(conn, a)) == 1


def test_old_notes_stop_showing(two):
    engine, a, _ = two
    with engine.begin() as conn:
        ids = [notes.leave(conn, a, f"old {i}") for i in range(3)]
        conn.execute(schema.notes.update().values(created_at=schema.now() - 8 * 86400))
        assert notes.open_notes(conn, a) == [] and len(notes.recent(conn, a)) == 3
        assert notes.answer(conn, a, ids[0], "late") is False       # no longer open
        assert notes.leave(conn, a, "new") is not None              # old ones do not count as open


def test_dismiss(two):
    engine, a, _ = two
    with engine.begin() as conn:
        nid = notes.leave(conn, a, "never mind")
        assert notes.dismiss(conn, a, nid) is True and notes.open_notes(conn, a) == []
        assert notes.dismiss(conn, a, nid) is False and notes.answer(conn, a, nid, "x") is False


def test_banner(two):
    engine, a, _ = two
    with engine.begin() as conn:
        assert notes.banner(conn, a, "Nan") == ""
        nid = notes.leave(conn, a, "Say 'install the fix' in the Claude chat")
        text = notes.banner(conn, a, "Nan")
        assert text.startswith("📌 Message for Nan from the Job Hunter maintainer")
        assert f"[n{nid}] Say 'install the fix' in the Claude chat" in text
        assert "answer_note" in text and text.endswith("\n\n")
