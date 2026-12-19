"""A job's history: who changed its status and when, kept as dated lines in the job's notes.

The email reader already writes lines such as "[2026-12-18] INTERVIEW invitation: <subject>". Changes made by the
assistant (the connector) and on the website get a line here too, so "why does this job say interview?" has an answer.
"""
from __future__ import annotations

import re
from datetime import datetime

DATED = re.compile(r"^\[\d{4}-\d{2}-\d{2}")


def with_status(notes: str | None, old: str | None, new: str, by: str) -> str:
    """The notes with one more line for this change (unchanged when the status stays the same)."""
    notes = notes or ""
    if (old or "") == new:
        return notes
    line = f"[{datetime.now():%Y-%m-%d %H:%M}] status: {old or 'none'} → {new} (by {by})"
    return (notes + "\n" + line).strip()


def lines(notes: str | None, last: int = 8) -> list[str]:
    """The dated lines of the notes, oldest first (the newest `last`)."""
    return [row.strip() for row in (notes or "").splitlines() if DATED.match(row.strip())][-last:]
