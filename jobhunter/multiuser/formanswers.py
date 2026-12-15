"""Answers to application-form questions, kept in Job Hunter so they are given once and used for every form.

Pocket stores a question here when a form asks something that is not in the profile ("Notice period?",
"How did you hear about us?"). You answer it once (in Pocket's chat, on the Questions page, or Muse through the
connector), and every later form - Pocket's and Muse's - uses that answer. Jobs that stopped only for a question
are tried again after you answer.

Same file and format as the form filler's own answers (formfill_ai: {norm(question): {question, answer, ...}}),
stored per user at users/{uid}/autoapply/form-answers.json.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import time

from ..formfill_ai import norm

MAX_ANSWER = 1000


def key(user_id: str) -> str:
    return f"users/{user_id}/autoapply/form-answers.json"


def load(files, user_id: str) -> dict:
    try:
        return json.loads(files.get(key(user_id)).decode("utf-8")) if files.exists(key(user_id)) else {}
    except (ValueError, OSError):
        return {}


def _save(files, user_id: str, data: dict) -> None:
    files.put(key(user_id), json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def pending(files, user_id: str) -> list[dict]:
    return [dict(v, key=k) for k, v in load(files, user_id).items() if not (v.get("answer") or "").strip()]


def answered(files, user_id: str) -> list[dict]:
    return sorted([dict(v, key=k) for k, v in load(files, user_id).items() if (v.get("answer") or "").strip()],
                  key=lambda e: e.get("question", "").lower())


def last_answered(files, user_id: str) -> float:
    return max([float(v.get("answered_at") or 0) for v in load(files, user_id).values()] or [0.0])


def find(data: dict, question: str) -> str | None:
    """The stored key for a question: same wording, a number from the list (1 = first waiting question), or the
    closest waiting / saved question when it clearly means the same."""
    q = (question or "").strip()
    if not q:
        return None
    waiting = [k for k, v in data.items() if not (v.get("answer") or "").strip()]
    if q.isdigit() and 1 <= int(q) <= len(waiting):
        return waiting[int(q) - 1]
    k = norm(q)
    if k in data:
        return k
    best, score = None, 0.0
    for other in data:
        r = difflib.SequenceMatcher(None, k, other).ratio()
        if k and (k in other or other in k):
            r = max(r, 0.9)
        if r > score:
            best, score = other, r
    return best if score >= 0.75 else None


def answer(files, user_id: str, question: str, text: str, add_new: bool = True) -> str:
    """Save an answer. Returns a short line saying what was saved (or why not)."""
    text = " ".join((text or "").split())[:MAX_ANSWER]
    data = load(files, user_id)
    k = find(data, question)
    if k is None:
        if not add_new or not norm(question):
            return f"No question like '{question[:80]}' is waiting."
        k = norm(question)
        data[k] = {"question": question.strip(" *"), "options": [], "jobs": [], "asked": dt.date.today().isoformat()}
    entry = data[k]
    if not text:                                     # an empty answer: back to "waiting"
        entry["answer"] = ""
        _save(files, user_id, data)
        return f"Cleared the answer to: {entry['question']}"
    options = entry.get("options") or []
    if options:                                      # a dropdown: use the site's own wording for the choice
        match = difflib.get_close_matches(text.lower(), [o.lower() for o in options], n=1, cutoff=0.6)
        if match:
            text = next(o for o in options if o.lower() == match[0])
    entry.update(answer=text, answered=dt.date.today().isoformat(), answered_at=time.time())
    _save(files, user_id, data)
    return f"Saved: {entry['question']} → {text}"


def forget(files, user_id: str, question: str) -> str:
    data = load(files, user_id)
    k = find(data, question)
    if k is None:
        return f"No saved question like '{question[:80]}'."
    q = data.pop(k).get("question", k)
    _save(files, user_id, data)
    return f"Removed: {q}"


def merge_run(files, user_id: str, run_bytes: bytes) -> None:
    """After an apply run: add the run's new questions (and answers it learned) without losing an answer you gave
    while the run was going (yours always wins)."""
    try:
        run = json.loads(run_bytes.decode("utf-8"))
    except ValueError:
        return
    stored = load(files, user_id)
    for k, v in run.items():
        mine = stored.get(k)
        if mine is None:
            stored[k] = v
        elif not (mine.get("answer") or "").strip() and (v.get("answer") or "").strip():
            stored[k] = {**mine, **v}
        else:                                        # keep my answer; remember which jobs asked
            jobs = list(dict.fromkeys((mine.get("jobs") or []) + (v.get("jobs") or [])))[-5:]
            stored[k] = {**mine, "jobs": jobs, "options": mine.get("options") or v.get("options") or []}
    _save(files, user_id, stored)


def listing(files, user_id: str, with_answers: bool = True) -> str:
    """Plain text for Pocket, Muse and notifications."""
    wait = pending(files, user_id)
    lines = []
    if wait:
        lines.append(f"{len(wait)} question(s) wait for an answer:")
        for n, e in enumerate(wait, 1):
            opts = e.get("options") or []
            where = f" (asked by {', '.join(e.get('jobs') or [])})" if e.get("jobs") else ""
            lines.append(f"{n}. {e['question']}{where}" + (f" - choices: {' / '.join(opts[:12])}" if opts else ""))
    else:
        lines.append("No questions are waiting.")
    if with_answers:
        done = answered(files, user_id)
        if done:
            lines.append(f"\n{len(done)} saved answer(s):")
            from ..salary import SALARY_Q
            lines += [f"- {e['question']} → " + ("per job: use 'Salary to ask' from job_details"
                                                 if SALARY_Q.search(e["question"]) else e["answer"]) for e in done]
    return "\n".join(lines)


def backfill_from_log(engine, files, user_id: str) -> int:
    """Questions from earlier runs that are only in the run report ('needs your answer: A | B'): add them as
    waiting questions. Returns how many were added."""
    from sqlalchemy import and_, select
    from .schema import apply_log, postings
    with engine.connect() as conn:
        rows = conn.execute(select(apply_log.c.detail, postings.c.title, postings.c.company)
                            .join(postings, postings.c.uid == apply_log.c.posting_uid, isouter=True)
                            .where(and_(apply_log.c.user_id == user_id, apply_log.c.outcome == "blocked",
                                        apply_log.c.detail.like("needs your answer:%")))).all()
    data, added = load(files, user_id), 0
    for detail, title, company in rows:
        for q in detail.split(":", 1)[1].split("|"):
            q = q.strip(" *:")
            k = norm(q)
            if not k or len(q) > 200 or q.startswith("the form is not complete") or q.startswith("(unlabelled"):
                continue
            where = f"{company or ''} - {title or ''}".strip(" -")
            if k not in data:
                data[k] = {"question": q, "answer": "", "options": [], "jobs": [], "asked": dt.date.today().isoformat()}
                added += 1
            if where and where not in data[k]["jobs"]:
                data[k]["jobs"] = (data[k]["jobs"] + [where])[-5:]
    if rows:
        _save(files, user_id, data)
    return added
