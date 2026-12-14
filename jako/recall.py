"""Pocket's long memory (RAG): finds what matters for the question in everything Pocket has talked about and knows.

Indexed, all on this computer with the small local embedding model Job Hunter already uses (no API, no cost):
  - every past conversation turn (Nan's message + the answer), from all channels
  - the facts Pocket was told to remember
  - Nan's profile (CV facts) and any notes put in  data/jako-knowledge/  (.md or .txt)
Before answering, the few most relevant pieces go into the question, so Pocket remembers things said weeks ago,
not just the last 12 messages.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

log = logging.getLogger("jako")

KNOWLEDGE_DIR = "jako-knowledge"
MIN_SCORE = {"fastembed": 0.42, "tfidf": 0.12}
CHUNK = 700


def _chunks(text: str, size: int = CHUNK) -> list[str]:
    """Split a document on blank lines into pieces of about `size` characters."""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if cur and len(cur) + len(para) > size:
            out.append(cur)
            cur = ""
        cur = (cur + "\n" + para).strip()
        while len(cur) > size * 1.5:
            out.append(cur[:size])
            cur = cur[size:]
    if cur:
        out.append(cur)
    return out


def _profile_text(root: Path) -> str:
    """Nan's CV facts as short lines (no phone number, address or birthday)."""
    try:
        import yaml
        p = yaml.safe_load((root / "config" / "profile.yaml").read_text(encoding="utf-8")) or {}
    except Exception:
        return ""
    lines = []
    for e in p.get("experience") or []:
        lines.append(f"Job: {e.get('title')} at {e.get('company')}, {e.get('location', '')} ({e.get('dates') or e.get('start', '')})."
                     + " " + " ".join(str(b) for b in (e.get("bullets") or [])[:6]))
    for e in p.get("education") or []:
        lines.append(f"Education: {e.get('degree')}, {e.get('school') or e.get('institution')} ({e.get('dates') or e.get('start', '')}).")
    for pr in p.get("projects") or []:
        lines.append(f"Project: {pr.get('name')} ({pr.get('stack', '')}): {pr.get('description') or pr.get('bullet') or ' '.join(map(str, pr.get('bullets') or []))}")
    skills = p.get("skills") or {}
    if isinstance(skills, dict):
        lines.append("Skills: " + "; ".join(f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in skills.items()))
    if p.get("default_summary"):
        lines.insert(0, "Summary: " + str(p["default_summary"]))
    if p.get("languages"):
        lines.append("Languages: " + ", ".join(map(str, p["languages"])))
    return "\n\n".join(lines)


class Recall:
    def __init__(self, memory, data_dir: Path, root: Path | None = None):
        self.mem = memory
        self.data_dir = Path(data_dir)
        self.root = Path(root) if root else self.data_dir.parent
        self._coll = None
        self._lock = threading.Lock()
        self.ready = False

    # ------------------------------------------------------------------ the index
    def _collection(self):
        if self._coll is None:
            from jobhunter.rag import Collection
            self._coll = Collection("jako-memory", folder=self.data_dir / "rag")
        return self._coll

    def _rows(self) -> list[dict]:
        rows = []
        msgs = self.mem._q("select id, channel, role, content, at from messages order by id")
        last_user = None
        for m in msgs:
            try:
                content = json.loads(m["content"])
            except ValueError:
                content = m["content"]
            if not isinstance(content, str):
                continue                                     # tool results and screenshots are not memories
            if m["role"] == "user":
                last_user = m
                last_user_text = content
            elif last_user is not None:
                day = (m["at"] or "")[:10]
                rows.append({"id": f"msg-{last_user['id']}",
                             "text": f"{day}: Nan said: {last_user_text[:600]}\nAnswer: {content[:900]}",
                             "meta": {"kind": "conversation", "day": day}})
                last_user = None
        for n, fact in enumerate(self.mem.facts()):
            rows.append({"id": f"fact-{fact[:80]}", "text": f"Fact about Nan: {fact}", "meta": {"kind": "fact"}})
        for n, chunk in enumerate(_chunks(_profile_text(self.root))):
            rows.append({"id": f"profile-{n}", "text": chunk, "meta": {"kind": "profile"}})
        folder = self.data_dir / KNOWLEDGE_DIR
        for f in sorted(folder.glob("*")) if folder.is_dir() else []:
            if f.suffix.lower() in (".md", ".txt"):
                for n, chunk in enumerate(_chunks(f.read_text(encoding="utf-8", errors="ignore"))):
                    rows.append({"id": f"note-{f.name}-{n}", "text": f"From {f.name}: {chunk}", "meta": {"kind": "note"}})
        return rows

    def sync(self) -> int:
        """Add whatever is new since last time. Cheap when nothing changed."""
        with self._lock:
            try:
                coll = self._collection()
                rows = self._rows()
                keep = {r["id"] for r in rows}
                gone = [i for i, it in enumerate(coll.items) if it["id"] not in keep]
                if gone:                                     # forgotten facts and removed notes leave the index too
                    import numpy as np
                    mask = np.ones(len(coll.items), bool)
                    mask[gone] = False
                    coll.items = [it for i, it in enumerate(coll.items) if mask[i]]
                    coll.vectors = coll.vectors[mask]
                changed = coll.upsert(rows)
                if changed or gone:
                    coll.save()
                self.ready = True
                return changed
            except Exception:
                log.exception("Memory index update failed")
                return 0

    def sync_later(self) -> None:
        threading.Thread(target=self.sync, daemon=True, name="jako-recall").start()

    # ------------------------------------------------------------------ looking things up
    def lookup(self, question: str, k: int = 4, skip_recent: set | None = None, budget: float = 1.5) -> list[str]:
        """Never makes Pocket wait: if memory is busy (re-indexing after a start) or slow, answer without it."""
        if not self.ready or not (question or "").strip():
            return []
        box: dict = {}

        def run():
            if not self._lock.acquire(timeout=budget):
                return
            try:
                box["hits"] = self._collection().search(question, k=k + 6)
            except Exception:
                log.exception("Memory lookup failed")
            finally:
                self._lock.release()
        th = threading.Thread(target=run, daemon=True, name="jako-recall-lookup")
        th.start()
        th.join(budget)
        if "hits" not in box:
            log.info("Memory lookup skipped (busy or slow); answering without it")
            return []
        hits = box["hits"]
        try:
            from jobhunter.rag import backend
            floor = MIN_SCORE.get(backend(), 0.3)
        except Exception:
            floor = 0.3
        out = []
        for score, item in hits:
            if score < floor or (skip_recent and item["id"] in skip_recent):
                continue
            out.append(item["text"])
            if len(out) >= k:
                break
        return out

    def recent_ids(self, channel: str, limit: int = 12) -> set:
        """Conversation turns already in the short history: no need to repeat them."""
        rows = self.mem._q("select id from messages where channel = ? and role = 'user' order by id desc limit ?",
                           (channel, limit))
        return {f"msg-{r['id']}" for r in rows}
