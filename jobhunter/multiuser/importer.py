"""Import applications made elsewhere (by hand, or by an assistant such as Muse) from an Excel or CSV file.

Each row says which job you applied to: company, job title, link, status, date. A row whose job is already in
your list gets its status updated. A row whose job Job Hunter never saw is added to your list with that status
(the web app may only read the shared job table, so the worker adds those).
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000

# Column names an exported sheet may use (English and German), checked as "the header contains this word".
COLUMNS = {
    "company": ["company", "employer", "organisation", "organization", "firma", "unternehmen", "arbeitgeber"],
    "title": ["job title", "title", "position", "role", "job", "stelle", "jobtitel"],
    "url": ["url", "link", "apply", "posting", "anzeige"],
    "status": ["status", "stage", "state"],
    "date": ["applied on", "date", "applied", "datum", "beworben am", "when"],
    "location": ["location", "city", "place", "ort", "standort"],
    "notes": ["note", "comment", "remark", "notiz", "bemerkung"],
}
ORDER = ["company", "url", "status", "date", "location", "notes", "title"]   # "title"/"job" last: broadest words

# What the file says -> Job Hunter's status. Unknown words count as "applied" (it is an applications list).
STATUS_WORDS = [
    ("offer", ["offer", "angebot", "zusage", "accepted"]),
    ("interview", ["interview", "gespräch", "gespraech", "call", "assessment", "test", "screening"]),
    ("rejected", ["reject", "declin", "absage", "abgelehnt", "not selected", "unsuccessful", "closed"]),
    ("skipped", ["withdraw", "skipped", "zurückgezogen"]),
    ("applied", ["applied", "submitted", "sent", "beworben", "done", "yes", "pending", "in review", "review"]),
]
RANK = {"new": 0, "prepared": 1, "skipped": 1, "applied": 2, "interview": 3, "offer": 4, "rejected": 5}

TEMPLATE = "Company,Job title,Link,Status,Applied on,Location,Notes\n" \
           "Example GmbH,Junior Data Analyst,https://example.com/jobs/123,applied,2026-12-10,Berlin,via Muse\n"


class ImportError_(ValueError):
    """Something the user can fix in the file (shown on the page)."""


def read_rows(filename: str, data: bytes) -> list[dict]:
    """The file's rows as dicts with the keys of COLUMNS (missing ones empty). Raises ImportError_."""
    if len(data) > MAX_BYTES:
        raise ImportError_("The file is too big (max 5 MB).")
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        table = _xlsx(data)
    elif name.endswith((".csv", ".txt")) or not name:
        table = _csv(data)
    else:
        raise ImportError_("Please upload an Excel file (.xlsx) or a CSV file.")
    table = [[_cell(v) for v in row] for row in table if any(_cell(v) for v in row)]
    if not table:
        raise ImportError_("The file is empty.")
    head_at, cols = _find_header(table)
    if "company" not in cols and "url" not in cols:
        raise ImportError_("No 'Company' or 'Link' column found. The first row should name the columns, "
                           "e.g. Company, Job title, Link, Status, Applied on.")
    rows = []
    for raw in table[head_at + 1:head_at + 1 + MAX_ROWS]:
        row = {k: (raw[i] if i < len(raw) else "") for k, i in cols.items()}
        row = {k: row.get(k, "") for k in COLUMNS}
        if not (row["company"] or row["url"]):
            continue
        row["status"] = status_of(row["status"])
        row["date"] = date_of(row["date"])
        rows.append(row)
    if not rows:
        raise ImportError_("No applications found under the column names.")
    return rows


def _xlsx(data: bytes) -> list[list]:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ImportError_("That Excel file could not be read. Save it as .xlsx (or CSV) and try again.")
    ws = wb.active
    out = [list(r) for _, r in zip(range(MAX_ROWS + 50), ws.iter_rows(values_only=True))]
    wb.close()
    return out


def _csv(data: bytes) -> list[list]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if "\x00" in text:
        raise ImportError_("That file is not a CSV or Excel file.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect))[:MAX_ROWS + 50]


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    return re.sub(r"\s+", " ", str(v)).strip()[:2000]


def _find_header(table: list[list[str]]) -> tuple[int, dict]:
    best = (0, {})
    for at, row in enumerate(table[:10]):                 # the header is one of the first rows
        cols: dict[str, int] = {}
        for i, head in enumerate(row):
            h = head.lower()
            for key in ORDER:
                if key not in cols and any(w in h for w in COLUMNS[key]):
                    cols[key] = i
                    break
        if len(cols) > len(best[1]):
            best = (at, cols)
    return best


def status_of(text: str) -> str:
    t = (text or "").lower()
    for status, words in STATUS_WORDS:
        if any(w in t for w in words):
            return status
    return "applied"


def date_of(text: str) -> str:
    t = (text or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%d %b %Y", "%b %d, %Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(t[:19], fmt).date().isoformat()
        except ValueError:
            continue
    return date.today().isoformat()


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def company_key(text: str) -> str:
    words = [w for w in norm(text).split() if w not in {"gmbh", "ag", "se", "inc", "ltd", "limited", "pvt", "private",
                                                         "co", "kg", "the", "group", "corp", "corporation", "llc"}]
    return " ".join(words)


LINKEDIN_ID = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d{6,})", re.I)


def url_key(url: str) -> str:
    u = (url or "").strip()
    m = LINKEDIN_ID.search(u)
    if m:
        return f"linkedin:{m.group(1)}"
    u = re.sub(r"^https?://(www\.)?", "", u.lower()).split("#")[0]
    u = re.sub(r"[?&](utm_[^&]*|ref[^&]*|src[^&]*|source[^&]*|trk[^&]*)", "", u)
    return u.rstrip("/?&")


def same_title(a: str, b: str) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or (len(a) > 8 and a in b) or (len(b) > 8 and b in a))


def find_posting(row: dict, candidates: list) -> str | None:
    """The uid of the job this row means, from postings rows (uid, company, title, url, apply_url)."""
    key = url_key(row["url"])
    if key:
        for c in candidates:
            if key in {url_key(c.url), url_key(c.apply_url)}:
                return c.uid
    comp = company_key(row["company"])
    if comp and row["title"]:
        for c in candidates:
            if company_key(c.company) == comp and same_title(c.title, row["title"]):
                return c.uid
    return None


def better(old: str, new: str) -> bool:
    """Never step back: an 'applied' row does not undo an interview you already marked."""
    return RANK.get(new, 2) >= RANK.get(old, 0)


def imported_job(row: dict):
    """A Job for an application Job Hunter never saw (source 'import')."""
    from ..models import Job
    ident = url_key(row["url"]) or f"{company_key(row['company'])}|{norm(row['title'])}"
    return Job(source="import", external_id=hashlib.sha1(ident.encode(), usedforsecurity=False).hexdigest()[:16],
               company=row["company"] or "(unknown company)", title=row["title"] or "(job title not given)",
               url=row["url"] if row["url"].startswith(("http://", "https://")) else "",
               location=row["location"], description="")


def run_import(engine, user_id: str, rows: list[dict]) -> dict:
    """Worker side: add the jobs Job Hunter never saw, then mark them with the imported status."""
    from sqlalchemy import and_, insert, select, update
    from .collect import save_postings
    from .schema import matches, now, users
    with engine.connect() as conn:
        region = (conn.execute(select(users.c.region).where(users.c.id == user_id)).scalar() or "germany").split(",")[0]
    jobs = [(row, imported_job(row)) for row in rows]
    save_postings(engine, [j for _, j in jobs], region)
    added = 0
    with engine.begin() as conn:
        for row, job in jobs:
            have = conn.execute(select(matches.c.status).where(and_(
                matches.c.user_id == user_id, matches.c.posting_uid == job.uid))).first()
            values = {"status": row["status"], "applied_at": row["date"],
                      "notes": ("Imported. " + row["notes"]).strip()[:2000]}
            if have:
                if better(have[0], row["status"]):
                    conn.execute(update(matches).where(and_(matches.c.user_id == user_id,
                                                            matches.c.posting_uid == job.uid)).values(**values))
                continue
            conn.execute(insert(matches).values(user_id=user_id, posting_uid=job.uid, score=0, matched_at=now(),
                                                excluded_reason="Added from your import", **values))
            added += 1
    return {"added": added}


def record_applications(engine, as_user, uid: str, rows: list[dict]) -> tuple[int, int, list[dict]]:
    """Mark these applications in the user's list (web import and the MCP connector share this).
    Returns (updated, kept a later status, rows for jobs Job Hunter never saw: queued to be added)."""
    from sqlalchemy import and_, func, insert, select, update
    from . import queue
    from .schema import matches, now, postings
    p, m = postings.c, matches.c
    updated = kept = 0
    left = []
    with as_user(engine, uid) as conn:
        mine = {r.posting_uid: r.status for r in conn.execute(select(m.posting_uid, m.status).where(m.user_id == uid))}
        own = conn.execute(select(p.uid, p.company, p.title, p.url, p.apply_url)
                           .join(matches, m.posting_uid == p.uid).where(m.user_id == uid)).all()
        names = sorted({r["company"].lower() for r in rows if r["company"]})
        urls = sorted({r["url"] for r in rows if r["url"]})
        others = []
        for start in range(0, max(len(names), len(urls)), 400):
            others += conn.execute(select(p.uid, p.company, p.title, p.url, p.apply_url).where(
                (func.lower(p.company).in_(names[start:start + 400])) | p.url.in_(urls[start:start + 400])
                | p.apply_url.in_(urls[start:start + 400]))).all()
        for row in rows:
            found = find_posting(row, own) or find_posting(row, others)
            if not found:
                left.append(row)
                continue
            values = {"status": row["status"], "applied_at": row["date"]}
            if found in mine:
                if not better(mine[found], row["status"]):
                    kept += 1
                    continue
                conn.execute(update(matches).where(and_(m.user_id == uid, m.posting_uid == found)).values(**values))
            else:
                conn.execute(insert(matches).values(user_id=uid, posting_uid=found, score=0, matched_at=now(),
                                                    excluded_reason="Added from your import", notes="Imported.",
                                                    **values))
            mine[found] = row["status"]
            updated += 1
        if left:
            queue.enqueue(conn, "import", {"rows": left}, uid, priority=2)
    return updated, kept, left
