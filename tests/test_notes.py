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
    """Plain information only: an assistant's safety filter blocks tool answers that tell it what to do."""
    engine, a, _ = two
    with engine.begin() as conn:
        assert notes.banner(conn, a, "Nan") == ""
        nid = notes.leave(conn, a, "Say 'install the fix' in the Claude chat")
        text = notes.banner(conn, a, "Nan")
        assert text == f"Note for Nan from the Job Hunter maintainer (n{nid}): Say 'install the fix' in the Claude chat\n\n"
        for word in ("📌", "tell them", "answer_note", "save it", "you must", "now"):
            assert word not in text.replace("Say 'install the fix' in the Claude chat", "")


# ------------------------------------------------------------------ the connector (what Muse talks to)
from jobhunter.multiuser import mcp  # noqa: E402
from jobhunter.multiuser.schema import as_user  # noqa: E402


def call(engine, user, name, **args):
    """One tools/call through the connector, as the assistant sends it. Returns (text, is_error)."""
    out = mcp.handle(engine, as_user, user, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})
    return out["result"]["content"][0]["text"], out["result"]["isError"]


@pytest.fixture()
def admin(two):
    engine, a, b = two
    return engine, {"id": a, "role": "admin", "name": "Nan K", "daily_tailor_limit": 10}, \
        {"id": b, "role": "user", "name": "Friend", "daily_tailor_limit": 10}


def test_admin_leaves_note_and_every_answer_carries_it(admin):
    engine, nan, _ = admin
    text, err = call(engine, nan, "leave_note", text="Install the fix")
    assert not err and "Note for Nan" not in text
    with as_user(engine, nan["id"]) as conn:
        nid = notes.open_notes(conn, nan["id"])[0]["id"]
    assert f"n{nid}" in text
    text, err = call(engine, nan, "stats")
    assert not err and text.startswith("Note for Nan from the Job Hunter maintainer (n")
    assert f"(n{nid}): Install the fix" in text and "Open:" in text


def test_answer_note_saves_and_banner_stops(admin):
    engine, nan, _ = admin
    call(engine, nan, "leave_note", text="one")
    call(engine, nan, "leave_note", text="two")
    call(engine, nan, "leave_note", text="three")
    with as_user(engine, nan["id"]) as conn:
        ids = [n["id"] for n in notes.open_notes(conn, nan["id"])]
    for given, said in ((f"n{ids[0]}", "yes"), (str(ids[1]), "no"), (ids[2], "later")):   # n12, "12" and 12
        text, err = call(engine, nan, "answer_note", note_id=given, answer=said)
        assert not err, text
    text, _ = call(engine, nan, "stats")
    assert "Note for Nan" not in text
    text, err = call(engine, nan, "read_notes")
    assert not err and "yes" in text and "no" in text and "later" in text and "three" in text


def test_non_admin_cannot_leave_or_read_notes(admin):
    engine, _, friend = admin
    for tool, args in (("leave_note", {"text": "hi"}), ("read_notes", {})):
        text, err = call(engine, friend, tool, **args)
        assert err and "maintainer" in text
    with as_user(engine, friend["id"]) as conn:
        assert notes.recent(conn, friend["id"]) == []


def test_fourth_note_refused(admin):
    engine, nan, _ = admin
    for n in range(3):
        assert not call(engine, nan, "leave_note", text=f"note {n}")[1]
    text, err = call(engine, nan, "leave_note", text="note 4")
    assert err and "3" in text
    assert call(engine, nan, "leave_note", text="  ")[1]                       # nothing to say


def test_answer_note_unknown_id(admin):
    engine, nan, friend = admin
    call(engine, nan, "leave_note", text="for Nan")
    with as_user(engine, nan["id"]) as conn:
        nid = notes.open_notes(conn, nan["id"])[0]["id"]
    for user, given in ((nan, 99999), (nan, "abc"), (nan, None), (friend, nid)):
        text, err = call(engine, user, "answer_note", note_id=given, answer="x")
        assert err, text
    assert call(engine, nan, "answer_note", note_id=nid, answer="")[1]          # an empty answer is not an answer
    with as_user(engine, nan["id"]) as conn:
        assert len(notes.open_notes(conn, nan["id"])) == 1


def test_failing_tool_still_carries_the_note(admin, monkeypatch):
    engine, nan, _ = admin
    call(engine, nan, "leave_note", text="Please answer me")
    text, err = call(engine, nan, "no_such_tool")
    assert err and text.startswith("Note for Nan from") and "Unknown tool" in text

    def boom(*a, **k):
        raise RuntimeError("database on fire")
    monkeypatch.setattr(mcp, "call_tool", boom)
    text, err = call(engine, nan, "stats")
    assert err and text.startswith("Note for Nan from") and "could not do that" in text


def test_a_notes_problem_never_breaks_an_answer(admin, monkeypatch):
    engine, nan, _ = admin

    def boom(*a, **k):
        raise RuntimeError("notes table gone")
    monkeypatch.setattr(notes, "banner", boom)
    text, err = call(engine, nan, "stats")
    assert not err and "Open:" in text


def test_user_without_a_name_is_addressed_as_you(admin):
    engine, nan, _ = admin
    call(engine, nan, "leave_note", text="hello")
    text, _ = call(engine, {**nan, "name": ""}, "stats")
    assert text.startswith("Note for you from")


def test_tools_list_has_the_three_tools(admin):
    engine, nan, _ = admin
    out = mcp.handle(engine, as_user, nan, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in out["result"]["tools"]}
    assert {"leave_note", "answer_note", "read_notes"} <= names and "stats" in names


# ------------------------------------------------------------------ the Admin page
def test_admin_page_shows_and_dismisses_notes(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
        uid = conn.execute(schema.users.select()).mappings().first()["id"]
    assert "Notes for you" not in c.get("/admin").text                  # nothing to show yet
    with as_user(engine, uid) as conn:
        open_id = notes.leave(conn, uid, "Shall I retry the <b>49</b> failed CVs?")
        done_id = notes.leave(conn, uid, "Install the fix?")
        notes.answer(conn, uid, done_id, "yes please")
    page_ = c.get("/admin").text
    assert "Notes for you" in page_ and "Shall I retry the &lt;b&gt;49&lt;/b&gt; failed CVs?" in page_
    assert "<b>49</b>" not in page_                                       # text is escaped
    assert "Install the fix?" in page_ and "yes please" in page_         # answered ones with their answer
    r = c.post(f"/admin/notes/{open_id}/dismiss", follow_redirects=False)
    assert r.status_code == 303
    with as_user(engine, uid) as conn:
        assert notes.open_notes(conn, uid) == []
    assert f"/admin/notes/{open_id}/dismiss" not in c.get("/admin").text   # no button for a closed note


def test_only_an_admin_can_dismiss_and_only_own_notes(client):
    c, engine, tmp = client
    sign_up(c, tmp)
    other = add_user(engine, "friend@example.com")
    with as_user(engine, other) as conn:
        theirs = notes.leave(conn, other, "for the friend")
    assert c.post(f"/admin/notes/{theirs}/dismiss", follow_redirects=False).status_code == 403   # not an admin
    with engine.begin() as conn:
        conn.execute(schema.users.update().where(schema.users.c.email == "new@example.com").values(role="admin"))
    c.post(f"/admin/notes/{theirs}/dismiss", follow_redirects=False)      # admin, but not their note
    with as_user(engine, other) as conn:
        assert len(notes.open_notes(conn, other)) == 1


def test_admin_can_leave_a_note_from_the_admin_page(client):
    """The maintainer's own chat may not have the connector tool: the Admin page can leave a note too."""
    c, engine, tmp = client
    sign_up(c, tmp)
    assert c.post("/admin/notes", data={"text": "hi"}, follow_redirects=False).status_code == 403   # not an admin
    with engine.begin() as conn:
        conn.execute(schema.users.update().values(role="admin"))
        uid = conn.execute(schema.users.select()).mappings().first()["id"]
    assert 'action="/admin/notes"' in c.get("/admin").text
    r = c.post("/admin/notes", data={"text": "  Please say yes or no  "}, follow_redirects=False)
    assert r.status_code == 303 and "saved" in r.headers["location"]
    with as_user(engine, uid) as conn:
        assert [n["text"] for n in notes.open_notes(conn, uid)] == ["Please say yes or no"]
    c.post("/admin/notes", data={"text": "two"}), c.post("/admin/notes", data={"text": "three"})
    r = c.post("/admin/notes", data={"text": "four"}, follow_redirects=False)
    assert "already%20open" in r.headers["location"] or "already+open" in r.headers["location"]
    assert "empty" in c.post("/admin/notes", data={"text": "   "}, follow_redirects=False).headers["location"]
    with as_user(engine, uid) as conn:
        assert len(notes.open_notes(conn, uid)) == 3
