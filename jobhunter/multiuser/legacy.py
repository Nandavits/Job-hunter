"""Move the one-person Job Hunter (your jobs, statuses, profile) into the many-user database as one account."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import and_, create_engine, insert, select, update

from ..storage import jobs_table
from .collect import save_postings
from .schema import matches, now, postings, profiles, users
from .security import new_id


def import_single_user(engine, email: str, old_db_url: str, config_dir: Path, files=None) -> dict:
    from ..models import Job
    email = email.strip().lower()
    with engine.begin() as conn:
        user = conn.execute(select(users).where(users.c.email == email)).mappings().first()
        if not user:
            uid = new_id()
            conn.execute(insert(users).values(id=uid, email=email, name="", password_hash="", email_verified=True,
                                              role="user", session_version=1, region="germany", matched_upto=0,
                                              daily_tailor_limit=10, disabled=False, created_at=now()))
        else:
            uid = user["id"]
        texts = {}
        for name, field in (("profile.yaml", "profile_yaml"), ("config.yaml", "config_yaml")):
            path = Path(config_dir) / name
            texts[field] = path.read_text(encoding="utf-8") if path.exists() else ""
        if conn.execute(select(profiles.c.user_id).where(profiles.c.user_id == uid)).first():
            conn.execute(update(profiles).where(profiles.c.user_id == uid).values(**texts, updated_at=now()))
        else:
            conn.execute(insert(profiles).values(user_id=uid, **texts, updated_at=now()))

    old = create_engine(old_db_url, future=True)
    with old.connect() as src:
        rows = [dict(r) for r in src.execute(select(jobs_table)).mappings()]
    old.dispose()
    jobs = []
    for r in rows:
        job = Job(source=r["source"], external_id=r["external_id"], company=r["company"] or "", title=r["title"] or "",
                  url=r["url"] or "", location=r["location"] or "", description=r["description"] or "",
                  apply_url=r["apply_url"] or "", posted_at=r["posted_at"] or "", remote=bool(r["remote"]))
        jobs.append((r, job))
    save_postings(engine, [j for _, j in jobs], "germany")
    added = 0
    with engine.begin() as conn:
        uid_map = {r["uid"]: j.uid for r, j in jobs}
        have = {r[0] for r in conn.execute(select(matches.c.posting_uid).where(matches.c.user_id == uid))}
        for r, job in jobs:
            if job.uid in have:
                continue
            files_note = " | ".join(p for p in (r.get("cv_path"), r.get("letter_path")) if p)
            conn.execute(insert(matches).values(
                user_id=uid, posting_uid=uid_map[r["uid"]], score=r["score"] or 0,
                excluded_reason=r["excluded_reason"] or "", matched_skills=r["matched_skills"] or "",
                german_required=bool(r["german_required"]), status=r["status"] or "new",
                notes=((r["notes"] or "") + (f"\nDocuments on the laptop: {files_note}" if files_note else "")).strip(),
                applied_at=r["applied_at"] or "", matched_at=now()))
            added += 1
        last = conn.execute(select(postings.c.seq).order_by(postings.c.seq.desc()).limit(1)).scalar() or 0
        conn.execute(update(users).where(and_(users.c.id == uid)).values(matched_upto=last))
    return {"user": uid, "jobs": len(rows), "added": added}
