"""RAG: Job Hunter learns from your own history.

Two collections, kept on your laptop in data/rag/:
  applications  every job you applied to: the ad, your CV title/summary, the cover letter, what HR wanted,
                and the OUTCOME (applied / rejected / interview / offer), updated from your job list
  answers       every application-form answer you gave (data/form-answers.json)

Retrieval:
  - a new job -> the most similar past applications, interviews first. They are given to the AI that writes
    the CV summary and letter as examples of what worked (facts still come ONLY from your profile), and are
    shown on the job page ("Similar jobs you applied to").
  - a new form question -> the saved answer to the most similar question (e.g. "What motivates you to join
    us?" finds your answer to "Why do you want to work here?"), only when it is clearly the same question.

Embeddings: a small multilingual model running locally (fastembed, paraphrase-multilingual-MiniLM-L12-v2,
English + German, no API key, no cost). Without fastembed it falls back to word matching (TF-IDF), so it
always works. Vectors are stored as numpy arrays; a few thousand items are searched in milliseconds.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from pathlib import Path

import numpy as np

from . import config

log = logging.getLogger("jobhunter")

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_embedder = None
_backend = ""
WORD = re.compile(r"[a-zäöüß0-9+#]+", re.I)
STOP = set("""a an the and or of to in on for with at by from as is are be you your we our us it this that
der die das und oder mit für von zu im in auf bei ist sind sie wir ihr ein eine""".split())


def _dir() -> Path:
    return config.DATA_DIR / "rag"


# --------------------------------------------------------------------------- embeddings
def backend() -> str:
    _load_embedder()
    return _backend


def _load_embedder():
    global _embedder, _backend
    if _backend:
        return _embedder
    try:
        from fastembed import TextEmbedding
        cache = os.environ.get("JOBHUNTER_MODEL_CACHE") or str(_dir() / "model")   # web app: one shared copy
        _embedder = TextEmbedding(model_name=MODEL, cache_dir=cache)
        _backend = "fastembed"
    except Exception as exc:                      # not installed or model not downloadable: word matching
        log.info("RAG: local embedding model not available (%s), using word matching", type(exc).__name__)
        _embedder, _backend = None, "tfidf"
    return _embedder


HASH_DIM = 4096


def _tfidf_vector(text: str) -> np.ndarray:
    """Hashed bag of words (+ word pairs), log-scaled; normalised later. Good enough for near-identical wording."""
    words = [w.lower() for w in WORD.findall(text or "") if w.lower() not in STOP and len(w) > 1]
    grams = words + [f"{a} {b}" for a, b in zip(words, words[1:])]
    v = np.zeros(HASH_DIM, dtype=np.float32)
    for g, n in Counter(grams).items():
        h = int(hashlib.md5(g.encode(), usedforsecurity=False).hexdigest()[:8], 16)
        v[h % HASH_DIM] += 1 + math.log(n)
    return v


def embed(texts: list[str]) -> np.ndarray:
    model = _load_embedder()
    if model is not None:
        vecs = np.array(list(model.embed([t[:2000] for t in texts])), dtype=np.float32)
    else:
        vecs = np.stack([_tfidf_vector(t) for t in texts]) if texts else np.zeros((0, HASH_DIM), np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.where(norms == 0, 1, norms)


# --------------------------------------------------------------------------- collections
class Collection:
    """Items (id, text, meta) + their vectors, saved as data/rag/<name>.json + .npy."""

    def __init__(self, name: str, folder: Path | None = None):
        self.name = name
        self.folder = Path(folder) if folder else None
        self.items: list[dict] = []
        self.vectors = np.zeros((0, 1), np.float32)
        self._load()

    def _paths(self):
        d = self.folder or _dir()
        return d / f"{self.name}.json", d / f"{self.name}.npy"

    def _load(self):
        meta, vec = self._paths()
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            if data.get("backend") == backend():          # model changed: rebuild
                self.items = data["items"]
                self.vectors = np.load(vec)
        except (OSError, ValueError, KeyError):
            self.items, self.vectors = [], np.zeros((0, 1), np.float32)
        if len(self.items) != len(self.vectors):
            self.items, self.vectors = [], np.zeros((0, 1), np.float32)

    def save(self):
        meta, vec = self._paths()
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"backend": backend(), "items": self.items}, ensure_ascii=False), encoding="utf-8")
        np.save(vec, self.vectors)

    def upsert(self, rows: list[dict]) -> int:
        """rows: {"id", "text", "meta"}. Only new or changed texts are embedded again. Returns how many changed."""
        index = {it["id"]: n for n, it in enumerate(self.items)}
        digest = lambda t: hashlib.sha1(t.encode(), usedforsecurity=False).hexdigest()[:12]
        todo = [r for r in rows if r["id"] not in index or self.items[index[r["id"]]].get("hash") != digest(r["text"])]
        for r in rows:                                   # meta (e.g. the outcome) may change without the text
            if r["id"] in index:
                self.items[index[r["id"]]]["meta"] = r.get("meta", {})
        if not todo:
            return 0
        vecs = embed([r["text"] for r in todo])
        if not len(self.vectors) or self.vectors.shape[1] != vecs.shape[1]:
            self.vectors = np.zeros((0, vecs.shape[1]), np.float32)
        for r, v in zip(todo, vecs):
            item = {"id": r["id"], "text": r["text"], "meta": r.get("meta", {}), "hash": digest(r["text"])}
            if r["id"] in index:
                self.items[index[r["id"]]] = item
                self.vectors[index[r["id"]]] = v
            else:
                index[r["id"]] = len(self.items)
                self.items.append(item)
                self.vectors = np.vstack([self.vectors, v[None, :]])
        return len(todo)

    def search(self, query: str, k: int = 3, exclude: set | None = None) -> list[tuple[float, dict]]:
        if not self.items or not (query or "").strip():
            return []
        q = embed([query])[0]
        if q.shape[0] != self.vectors.shape[1]:
            return []
        scores = self.vectors @ q
        out = []
        for n in np.argsort(-scores):
            item = self.items[int(n)]
            if exclude and item["id"] in exclude:
                continue
            out.append((float(scores[n]), item))
            if len(out) >= k:
                break
        return out


# --------------------------------------------------------------------------- 1. past applications
OUTCOME_RANK = {"offer": 0, "interview": 1, "applied": 2, "rejected": 3}


def _job_text(job: dict) -> str:
    return f"{job.get('title', '')}\n{job.get('company', '')}\n{(job.get('description') or '')[:1500]}"


def sync_applications(store) -> int:
    """Index every job you applied to (with its letter, HR list and outcome). Cheap: only changes are embedded."""
    from .dedupe import APPLIED_STATUSES
    rows = []
    for status in APPLIED_STATUSES:
        for job in store.list(status=status, limit=2000):
            info = {}
            cv = job.get("cv_path") or ""
            if cv:
                try:
                    info = json.loads((Path(cv).parent / "tailoring.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    info = {}
            rows.append({"id": job["uid"], "text": _job_text(job), "meta": {
                "title": job.get("title", ""), "company": job.get("company", ""), "outcome": status,
                "applied": str(job.get("applied_at") or job.get("updated_at") or "")[:10],
                "cv_title": info.get("title", ""), "summary": info.get("summary", ""),
                "letter": info.get("letter", []), "what_hr_wants": info.get("what_hr_wants", [])}})
    col = Collection("applications")
    changed = col.upsert(rows)
    if changed or rows:
        col.save()
    return changed


def similar_applications(job: dict, k: int = 3, min_score: float | None = None) -> list[dict]:
    """Past applications most like this job; interviews and offers first among close matches."""
    col = Collection("applications")
    floor = min_score if min_score is not None else (0.55 if backend() == "fastembed" else 0.15)
    hits = [(s, it) for s, it in col.search(_job_text(job), k=8, exclude={job.get("uid")}) if s >= floor]
    hits.sort(key=lambda h: (OUTCOME_RANK.get(h[1]["meta"].get("outcome"), 9), -h[0]))
    return [{**h[1]["meta"], "similarity": round(h[0], 2)} for h in hits[:k]]


def examples_for_prompt(job: dict) -> str:
    """Text block for the tailoring prompt: what you wrote for similar jobs and how it went."""
    past = similar_applications(job)
    if not past:
        return ""
    parts = []
    for p in past:
        letter = " ".join(p.get("letter") or [])[:900]
        parts.append(f"- {p['title']} at {p['company']} -> outcome: {p['outcome'].upper()}\n"
                     f"  CV summary used: {p.get('summary', '')[:400]}\n  Letter used: {letter}")
    return ("\n\nPAST APPLICATIONS TO SIMILAR JOBS (retrieved from the candidate's own history). Learn from what "
            "led to INTERVIEW/OFFER and avoid repeating what was REJECTED. Use them only for angle and emphasis: "
            "every fact must still come from the candidate profile, and do not copy sentences.\n" + "\n".join(parts))


# --------------------------------------------------------------------------- 2. form answers
def sync_answers() -> int:
    from .formfill_ai import load
    rows = [{"id": key, "text": entry.get("question") or key, "meta": {"answer": entry.get("answer", "")}}
            for key, entry in load().items() if (entry or {}).get("answer")]
    col = Collection("answers")
    changed = col.upsert(rows)
    if changed:
        col.save()
    return changed


def similar_answer(question: str) -> tuple[str, str, float]:
    """(answer, the saved question it came from, similarity) when a saved question means the same; else ('', '', 0)."""
    try:
        sync_answers()
        hits = Collection("answers").search(question, k=1)
    except Exception as exc:
        log.debug("RAG answer lookup failed: %s", exc)
        return "", "", 0.0
    if not hits:
        return "", "", 0.0
    score, item = hits[0]
    floor = 0.86 if backend() == "fastembed" else 0.75     # only clearly the same question
    if score < floor or not same_kind(question, item["text"]):
        return "", "", score
    return item["meta"].get("answer", ""), item["text"], score


NUMBERS = re.compile(r"\b(salary|gehalt|years?|jahre|notice|kündigungsfrist|date|datum|start|phone|telefon|"
                     r"postal|plz|zip|iban|age|alter)\b", re.I)


def same_kind(a: str, b: str) -> bool:
    """Guard: never reuse an answer across different kinds of facts (salary vs. start date, etc.)."""
    ka = {m.lower() for m in NUMBERS.findall(a)}
    kb = {m.lower() for m in NUMBERS.findall(b)}
    return ka == kb
