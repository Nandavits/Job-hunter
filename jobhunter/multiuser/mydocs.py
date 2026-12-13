"""My documents: certificates, transcripts, contracts, payslips … that some employers ask for when you apply.

Each person's files live in file storage under users/<id>/documents/<doc id>/<file name>, with a small list in
users/<id>/documents/index.json. Only the owner sees them on the Profile page, and an assistant (Muse, Claude)
can fetch them through that person's own connector address (tool list_documents).
"""
from __future__ import annotations

import json
import re
import secrets
import time

MAX_BYTES = 10 * 1024 * 1024
MAX_DOCS = 30

KINDS = {
    "degree": "Degree certificate",
    "transcript": "Transcript / marks",
    "study": "Certificate of study (Immatrikulation)",
    "contract": "Work contract",
    "payslip": "Payslip",
    "reference": "Reference letter (Arbeitszeugnis)",
    "language": "Language certificate",
    "visa": "Residence / work permit",
    "other": "Other",
}

# what each kind of file must start with (a renamed .exe is not a PDF)
MAGIC = {".pdf": (b"%PDF",), ".doc": (b"\xd0\xcf\x11\xe0",), ".docx": (b"PK",), ".jpg": (b"\xff\xd8",),
         ".jpeg": (b"\xff\xd8",), ".png": (b"\x89PNG",)}
MEDIA = {".pdf": "application/pdf", ".doc": "application/msword",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _index_key(uid: str) -> str:
    return f"users/{uid}/documents/index.json"


def list_docs(files, uid: str) -> list[dict]:
    try:
        if not files.exists(_index_key(uid)):
            return []
        return json.loads(files.get(_index_key(uid)) or b"[]")
    except Exception:
        return []


def _save_index(files, uid: str, docs: list[dict]) -> None:
    files.put(_index_key(uid), json.dumps(docs, ensure_ascii=False).encode())


def safe_name(name: str) -> str:
    """A name for the list (spaces allowed)."""
    name = re.sub(r"[^\w.\- ]+", "_", str(name or "")).strip(" ._") or "document"
    return name[:80]


def file_stem(name: str) -> str:
    """A file name the store accepts: letters, digits, "-" and "_" only (no spaces, dots or umlauts)."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", plain).strip("_-") or "document"
    return stem[:60]


def add_doc(files, uid: str, kind: str, label: str, filename: str, data: bytes) -> dict:
    """Store one document. Raises ValueError with a message for the person."""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in (filename or "") else ""
    if ext not in MAGIC:
        raise ValueError("Please upload a PDF, Word (.doc/.docx), JPG or PNG file.")
    if not data:
        raise ValueError("That file is empty.")
    if len(data) > MAX_BYTES:
        raise ValueError("That file is larger than 10 MB.")
    if not data.startswith(MAGIC[ext]):
        raise ValueError(f"That file is not a real {ext[1:].upper()} file.")
    docs = list_docs(files, uid)
    if len(docs) >= MAX_DOCS:
        raise ValueError(f"You can keep up to {MAX_DOCS} documents: remove one first.")
    kind = kind if kind in KINDS else "other"
    doc_id = secrets.token_hex(5)
    stem = file_stem(filename.rsplit(".", 1)[0])
    key = f"users/{uid}/documents/{doc_id}/{stem}{ext}"
    files.put(key, data)
    doc = {"id": doc_id, "kind": kind, "name": safe_name(label) if label.strip() else KINDS[kind],
           "file": f"{stem}{ext}", "key": key, "size": len(data), "at": time.time()}
    _save_index(files, uid, [doc] + docs)
    return doc


def find_doc(files, uid: str, doc_id: str) -> dict | None:
    return next((d for d in list_docs(files, uid) if d["id"] == doc_id), None)


def delete_doc(files, uid: str, doc_id: str) -> bool:
    docs = list_docs(files, uid)
    keep = [d for d in docs if d["id"] != doc_id]
    if len(keep) == len(docs):
        return False
    files.delete_prefix(f"users/{uid}/documents/{doc_id}/")
    _save_index(files, uid, keep)
    return True


def media_type(doc: dict) -> str:
    return MEDIA.get("." + doc["file"].rsplit(".", 1)[-1].lower(), "application/octet-stream")


def size_text(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{max(1, n // 1024)} KB"


def card(files, uid: str, esc) -> str:
    docs = list_docs(files, uid)
    rows = "".join(
        f'<tr><td><a href="/account/documents/{esc(d["id"])}">{esc(d["name"])}</a></td>'
        f'<td>{esc(KINDS.get(d["kind"], d["kind"]))}</td><td class="muted">{esc(d["file"])} · {size_text(d["size"])}</td>'
        f'<td><form method="post" action="/account/documents/{esc(d["id"])}/delete" style="margin:0">'
        f'<button class="btn g sm">Remove</button></form></td></tr>' for d in docs)
    options = "".join(f'<option value="{k}">{esc(v)}</option>' for k, v in KINDS.items())
    return (
        '<div class="card"><h3>My documents (certificates, contracts, payslips)</h3>'
        '<p class="muted">For employers that ask for them when you apply. Only you see them here; your assistant '
        '(Muse, Claude) can fetch them through your connector address and attaches one only when an application '
        'asks for it. Payslips and contracts show your salary and personal data, so they are never sent otherwise.</p>'
        + (f'<table><tr><th>Name</th><th>Type</th><th>File</th><th></th></tr>{rows}</table>' if docs
           else '<p>No documents yet.</p>')
        + '<form method="post" action="/account/documents" enctype="multipart/form-data" '
          'style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">'
          f'<select name="kind" style="margin:0;width:auto">{options}</select>'
          '<input name="label" placeholder="Name, e.g. B.Tech degree certificate" maxlength="80" style="margin:0;max-width:280px">'
          '<input type="file" name="doc" accept=".pdf,.doc,.docx,.jpg,.jpeg,.png" required style="margin:0;max-width:260px">'
          '<button>Upload</button></form>'
          '<p class="muted">PDF, Word, JPG or PNG, up to 10 MB each. PDF is best: most application forms only take PDF.</p>'
          '</div>')
