# Notes Through The Assistant Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A maintainer leaves a short note for the owner; the owner's assistant (Muse) relays it from every connector answer and saves his reply.

**Architecture:** A per-user `notes` table and a small module `jobhunter/multiuser/notes.py` own all note rules. The MCP connector (`mcp.py`) gets three tools and prefixes open notes to every other tool answer. The Admin page lists open notes with a Dismiss button.

**Tech Stack:** Python, SQLAlchemy Core, FastAPI, pytest; PostgreSQL with row-level security in production, SQLite in tests.

**Spec:** `docs/superpowers/specs/2026-12-18-notes-through-the-assistant-design.md`

## Global Constraints

- Existing tool names and arguments do not change.
- At most 3 open notes per user; note text at most 500 characters; answer at most 1000 characters.
- Open note = `answer` empty, `dismissed_at` empty, younger than 7 days (604800 s).
- Only a user with `role == "admin"` may leave or read notes through the connector.
- A note is visible only to its own user (RLS policy `own_rows` on `notes`, like `apply_log`).
- No personal data in commits. Commit as `git -c user.name=Nan -c user.email=nandavits586@gmail.com commit`, no trailers.

## Review Focus

- A non-admin connector calls `leave_note`: refused, nothing stored.
- A fourth open note: refused with a text that says 3 are open.
- `answer_note` with an unknown, foreign or already answered id: an error text, nothing changed.
- A note older than 7 days: not prefixed any more, still listed by `read_notes`.
- A tool that raises: the error answer still carries the open notes (the owner must hear them even when a call fails).

---

### Task 1: Notes storage and rules

**Files:**
- Modify: `jobhunter/multiuser/schema.py` (table `notes`, migration `_m26_notes`, append to `MIGRATIONS`)
- Create: `jobhunter/multiuser/notes.py`
- Test: `tests/test_notes.py`

**Interfaces:**
- Produces (all take a SQLAlchemy `conn` already scoped to the user, and `uid: str`):
  - `MAX_OPEN = 3`, `MAX_TEXT = 500`, `MAX_ANSWER = 1000`, `KEEP = 7 * 86400`
  - `leave(conn, uid, text) -> int | None` (new id; `None` when 3 are open or the text is empty)
  - `open_notes(conn, uid) -> list[dict]` (keys `id`, `text`, `created_at`; oldest first)
  - `answer(conn, uid, note_id: int, text) -> bool` (False for unknown / foreign / answered / dismissed)
  - `dismiss(conn, uid, note_id: int) -> bool`
  - `recent(conn, uid, limit=10) -> list[dict]` (keys `id`, `text`, `created_at`, `answer`, `answered_at`, `dismissed_at`; newest first)
  - `banner(conn, uid, first_name: str) -> str` ("" when nothing is open)

- [ ] **Step 1: Write the failing tests** in `tests/test_notes.py` (use the `env` fixture of `tests/test_multiuser.py` style: migrated SQLite engine, two users from `add_user`):
  - `test_leave_open_answer`: leave → id; `open_notes` has it; `answer(id, "ok")` True; `open_notes` empty; `recent` shows the answer; second `answer` False.
  - `test_limits`: 501-character text stored as 500; fourth `leave` returns None; empty text returns None.
  - `test_other_user_cannot_see_or_answer`: user B's `open_notes` empty and `answer(B, id_of_A)` False.
  - `test_old_notes_stop_showing`: set `created_at = now() - 8 * 86400`; `open_notes` empty, `recent` still has it, and a new `leave` is allowed (old ones do not count as open).
  - `test_banner`: `banner(conn, uid, "Nan")` contains `"📌 Message for Nan"`, `"[n<id>]"`, the text and `"answer_note"`; "" when none open.
- [ ] **Step 2: Run** `python -m pytest -q tests/test_notes.py` - expected: fails (module `notes` missing).
- [ ] **Step 3: Implement** the table (columns `id` Integer PK autoincrement, `user_id` String(36) indexed, `text` Text, `created_at` Float, `answer` Text default "", `answered_at` Float nullable, `dismissed_at` Float nullable), `_m26_notes` (create; on PostgreSQL enable RLS with policy `own_rows` exactly as `_m23_autoapply` does for `apply_log`, and `GRANT SELECT, INSERT, UPDATE ON notes` plus `GRANT USAGE, SELECT ON SEQUENCE notes_id_seq` to `APP_ROLE`), and `notes.py`. Banner text, exact:
  `📌 Message for {first_name} from the Job Hunter maintainer (tell them now, then go on with what they asked):` then one line per note `[n{id}] {text}`, then `When they answer, save it with answer_note (note_id, answer).` and a blank line.
- [ ] **Step 4: Run** `python -m pytest -q tests/test_notes.py` - expected: all pass.
- [ ] **Step 5: Commit** "Notes for the user: storage and rules".

### Task 2: Connector tools and the banner on every answer

**Files:**
- Modify: `jobhunter/multiuser/mcp.py` (`TOOLS`, `call_tool`, `handle`, server instructions)
- Test: `tests/test_notes.py`

**Interfaces:**
- Consumes: everything Task 1 produces.
- Produces: tools `leave_note {text}`, `answer_note {note_id, answer}`, `read_notes {}`; `handle` prefixes `notes.banner(...)` to the text of every `tools/call` answer except `leave_note` and `read_notes`.

- [ ] **Step 1: Write the failing tests:**
  - `test_admin_leaves_note_and_every_answer_carries_it`: admin user dict `{"id": uid, "role": "admin", "name": "Nan K"}`; `call_tool(..., "leave_note", {"text": "Install the fix"})` → not error, text has `n<id>`; then `handle(engine, as_user, user, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "stats", "arguments": {}}})` → the content text starts with `"📌 Message for Nan"` and still contains `"Open:"`.
  - `test_answer_note_saves_and_banner_stops`: `answer_note {note_id: "n<id>", answer: "yes"}` (accept `"n12"`, `"12"` and `12`) → not error; next `stats` answer has no `📌`; `read_notes` shows `yes`.
  - `test_non_admin_cannot_leave_or_read_notes`: role `user` → error text, nothing stored.
  - `test_fourth_note_refused`, `test_answer_note_unknown_id` (error text, `isError` true).
  - `test_failing_tool_still_carries_the_note`: call an unknown tool name through `handle` → text starts with the banner.
  - `test_tools_list_has_the_three_tools`.
- [ ] **Step 2: Run** the new tests - expected: fail (unknown tool).
- [ ] **Step 3: Implement.** In `handle`, read the banner in its own short `as_user` connection after the tool ran, inside `try/except Exception` that logs and returns "" (a notes problem must never break a tool answer). First name = first word of `user.get("name")`, else "you". Add one paragraph "NOTES" to the server instructions: relay a `📌 Message` to the user at once, and save their answer with `answer_note`.
- [ ] **Step 4: Run** `python -m pytest -q tests/test_notes.py tests/test_autoapply.py` - expected: all pass.
- [ ] **Step 5: Commit** "Connector: leave, relay and answer notes".

### Task 3: Admin page card

**Files:**
- Modify: `jobhunter/multiuser/api.py` (admin page; new route `POST /admin/notes/{note_id}/dismiss`)
- Test: `tests/test_notes.py`

**Interfaces:**
- Consumes: `notes.open_notes`, `notes.dismiss`, `notes.recent`.

- [ ] **Step 1: Write the failing test** `test_admin_page_shows_and_dismisses_notes` (fixture `client`, `sign_up`, make the user admin, leave a note): `GET /admin` contains `"Notes for you"` and the escaped note text; `POST /admin/notes/<id>/dismiss` redirects; afterwards the text is gone from `GET /admin` and `open_notes` is empty. Also: an answered note is listed under the card with its answer.
- [ ] **Step 2: Run** it - expected: fails.
- [ ] **Step 3: Implement** the card above the Queue table (hidden when there are no notes in `recent`), HTML-escaped with the page's `esc`.
- [ ] **Step 4: Run** `timeout 590 python -m pytest -q` - expected: everything passes.
- [ ] **Step 5: Commit** "Admin: notes card".

### Task 4: Deliver and wire up

- [ ] **Step 1:** `git pull --rebase origin main`, push.
- [ ] **Step 2:** Install on the server between two job-search runs (Admin "⬆ Update from GitHub" when the last search is done), wait about 7 minutes, confirm "Running: <commit>" and all workers alive.
- [ ] **Step 3:** Live check through the Job Hunter connector: `leave_note` a test note, call `stats` and see the banner, `answer_note`, call `stats` and see it gone, `read_notes` shows the answer.
- [ ] **Step 4:** Update the scheduled task "Job Hunter daily health check": at the start call `read_notes` and use new answers; when it reports a problem or has a question, also `leave_note` one short line.
