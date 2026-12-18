"""Short notes for one user, relayed by their assistant.

The person who looks after the server (or the daily health check) leaves a note; while it is open, every answer
the connector gives the user's assistant starts with it, and the assistant saves the user's reply.
Every function takes a connection and the user's id and only ever touches that user's notes.
"""
from __future__ import annotations

from sqlalchemy import and_, insert, select, update

from .schema import notes, now

MAX_OPEN = 3
MAX_TEXT = 500
MAX_ANSWER = 1000
KEEP = 7 * 86400          # an unanswered note stops showing after a week


def _open(uid: str):
    return and_(notes.c.user_id == uid, notes.c.answered_at.is_(None), notes.c.dismissed_at.is_(None),
                notes.c.created_at > now() - KEEP)


def open_notes(conn, uid: str) -> list[dict]:
    rows = conn.execute(select(notes.c.id, notes.c.text, notes.c.created_at).where(_open(uid))
                        .order_by(notes.c.id)).mappings().all()
    return [dict(r) for r in rows]


def leave(conn, uid: str, text) -> int | None:
    """The new note's id; None when the text is empty or three notes are already open."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    if not text or len(open_notes(conn, uid)) >= MAX_OPEN:
        return None
    return int(conn.execute(insert(notes).values(user_id=uid, text=text, created_at=now(), answer=""))
               .inserted_primary_key[0])


def answer(conn, uid: str, note_id: int, text) -> bool:
    """Save the user's reply to an open note of theirs. False when there is no such open note."""
    done = conn.execute(update(notes).where(and_(_open(uid), notes.c.id == int(note_id)))
                        .values(answer=str(text or "").strip()[:MAX_ANSWER], answered_at=now()))
    return done.rowcount == 1


def dismiss(conn, uid: str, note_id: int) -> bool:
    done = conn.execute(update(notes).where(and_(_open(uid), notes.c.id == int(note_id))).values(dismissed_at=now()))
    return done.rowcount == 1


def recent(conn, uid: str, limit: int = 10) -> list[dict]:
    rows = conn.execute(select(notes.c.id, notes.c.text, notes.c.created_at, notes.c.answer, notes.c.answered_at,
                               notes.c.dismissed_at).where(notes.c.user_id == uid)
                        .order_by(notes.c.id.desc()).limit(limit)).mappings().all()
    return [dict(r) for r in rows]


def banner(conn, uid: str, first_name: str) -> str:
    """What every connector answer starts with while a note is open ("" otherwise)."""
    rows = open_notes(conn, uid)
    if not rows:
        return ""
    lines = [f"📌 Message for {first_name} from the Job Hunter maintainer (tell them now, then go on with what "
             f"they asked):"]
    lines += [f"[n{r['id']}] {r['text']}" for r in rows]
    lines.append("When they answer, save it with answer_note (note_id, answer).")
    return "\n".join(lines) + "\n\n"
