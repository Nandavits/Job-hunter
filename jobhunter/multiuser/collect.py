"""Collect jobs ONCE for everybody, then score them for each user.

The old way (one full search per user) does not scale: 100 users × 20-40 minutes = 30-60 hours per round, and
every job site sees 100 visitors. Here:

  1. collect  (one task every 30 minutes): the union of all users' sources and search words is searched once
     per region (Germany, India); every job goes into `postings` once.
  2. match    (one task per user): only postings newer than the user's last match are scored against that
     user's profile and settings. Pure computation, a few seconds per user.
  3. tailor   (per job, only for users with their own AI key, within their daily budget).
"""
from __future__ import annotations

import re
import json
import time
import logging
from datetime import date

import yaml
from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.engine import Engine

from ..config import Settings
from ..models import Job
from .queue import enqueue
from .schema import matches, now, postings, profiles, secrets_table, service_settings, usage, users

log = logging.getLogger("jobhunter")
SLOT = 30 * 60                    # one collect round every 30 minutes
MATCH_BATCH = 5000                # postings scored per match task (the next task continues)
KEEP_DROPPED = ("title not in target",)   # dropped jobs not worth remembering for the user


# --------------------------------------------------------------------------- settings
_default_config: dict | None = None


def default_config() -> dict:
    """The company's default settings (config.example.yaml); each user's own config overrides parts of it."""
    global _default_config
    if _default_config is None:
        from ..config import EXAMPLES_DIR, ROOT
        for path in (ROOT / "config" / "config.example.yaml", EXAMPLES_DIR / "config.example.yaml"):
            if path.exists():
                _default_config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                break
        else:
            _default_config = {}
    return _default_config


def _merge(base: dict, mine: dict) -> dict:
    out = dict(base)
    for key, value in (mine or {}).items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def plain_dates(value):
    """YAML turns  2026-12-01  (without quotes) into a date; everything after expects text (JSON for the AI)."""
    import datetime as _dt
    if isinstance(value, dict):
        return {k: plain_dates(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain_dates(v) for v in value]
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    return value


def plain_lists(profile: dict) -> dict:
    """Languages, certifications and skills written as small tables ({language: German, level: B1}) become one line
    of text ('German (B1)'): CVs, letters and checks expect text there."""
    from ..documents import as_text
    if not isinstance(profile, dict):
        return {}
    out = dict(profile)
    for key in ("languages", "certifications", "interests", "hobbies"):
        if isinstance(out.get(key), list):
            out[key] = [as_text(x) for x in out[key] if as_text(x)]
    if isinstance(out.get("skills"), dict):
        out["skills"] = {cat: ([as_text(x) for x in items if as_text(x)] if isinstance(items, list) else
                               [x.strip() for x in str(items).split(",") if x.strip()] if isinstance(items, str) else
                               [as_text(items)])
                         for cat, items in out["skills"].items()}
    elif isinstance(out.get("skills"), list):
        out["skills"] = {"Skills": [as_text(x) for x in out["skills"] if as_text(x)]}
    if out.get("projects"):
        out["projects"] = plain_projects(out["projects"])
    return out


def plain_projects(projects) -> list[dict]:
    """Every project as {name, stack, bullet, more}, however the user wrote it: without 'stack', with 'tools' as a
    list, with 'description' or several 'bullets', or just a name. A project without a name is left out."""
    from ..documents import as_text

    def words(value) -> str:
        return ", ".join(as_text(x) for x in value if as_text(x)) if isinstance(value, list) else as_text(value)

    def first(p: dict, *keys):
        return next((p[k] for k in keys if p.get(k)), "")
    out = []
    for p in projects if isinstance(projects, list) else []:
        if not isinstance(p, dict):
            p = {"name": as_text(p)}
        name = as_text(first(p, "name", "title", "project"))
        if not name:
            continue
        lines = first(p, "bullets", "points", "highlights")
        lines = [as_text(x) for x in lines if as_text(x)] if isinstance(lines, list) else ([as_text(lines)] if lines else [])
        bullet = as_text(first(p, "bullet", "description", "summary", "details")) or (lines.pop(0) if lines else "")
        more = p.get("more") if isinstance(p.get("more"), list) else ([p["more"]] if p.get("more") else [])
        out.append({**p, "name": name, "stack": words(first(p, "stack", "tools", "tech", "technologies", "skills")),
                    "bullet": bullet, "more": [as_text(x) for x in more if as_text(x)] + lines})
    return out


def user_settings(profile_yaml: str, config_yaml: str) -> Settings:
    profile = plain_lists(plain_dates(yaml.safe_load(profile_yaml or "") or {}))
    mine = plain_dates(yaml.safe_load(config_yaml or "") or {})
    return Settings(config=_merge(default_config(), mine), profile=profile)


REGIONS = ("germany", "india")


def regions_of(value: str | None) -> list[str]:
    """A user's search regions: "germany", "india" or both ("germany,india")."""
    out = [r.strip().lower() for r in (value or "germany").split(",") if r.strip().lower() in REGIONS]
    return out or ["germany"]


def for_region(settings: Settings, region: str) -> Settings:
    """The same settings, searching in one region (the filters read search.region)."""
    return Settings(config=_merge(settings.config, {"search": {"region": region}}), profile=settings.profile)


def region_of_job(job, regions: list[str]) -> str:
    """Which of the user's regions an alert-email job belongs to (by its location)."""
    from ..region import in_india
    if "india" in regions and in_india(job.location or "", getattr(job, "remote", False)):
        return "india"
    return "germany" if "germany" in regions else regions[0]


def active_users(conn) -> list[dict]:
    """Users whose jobs are searched: verified, not disabled, with a profile."""
    q = (select(users.c.id, users.c.role, users.c.region, users.c.matched_upto, profiles.c.profile_yaml, profiles.c.config_yaml)
         .join(profiles, profiles.c.user_id == users.c.id)
         .where(and_(users.c.email_verified.is_(True), users.c.disabled.is_(False),
                     func.length(func.coalesce(profiles.c.profile_yaml, "")) > 20)))
    return [dict(r) for r in conn.execute(q).mappings()]


def merged_settings(all_settings: list[Settings], region: str) -> Settings:
    """One search that covers every user of a region: their companies and search words together."""
    base = _merge(default_config(), {"search": {"region": region}})
    companies, seen, words, per_user = [], set(), [], []
    flags: dict[str, dict] = {}
    for s in all_settings:
        src = s.sources
        for c in src.get("companies") or []:
            key = (c.get("ats"), str(c.get("slug") or c.get("host") or c.get("name") or "").lower())
            if key not in seen:
                seen.add(key)
                companies.append(c)
        per_user.append(list((src.get("arbeitsagentur") or {}).get("queries") or []))
        for name in ("englishjobs", "arbeitnow", "amazon", "databerlin"):
            if isinstance(src.get(name), dict) and src[name].get("enabled"):
                flags[name] = {**flags.get(name, {}), **src[name]}
    # Take each person's search words in turn (1st of each, then 2nd of each ...): sources that only use the
    # first few words (Adzuna, Jooble, careers sites) then search for everybody's main roles, not one person's.
    for i in range(max((len(x) for x in per_user), default=0)):
        for user_words in per_user:
            if i < len(user_words) and user_words[i].lower() not in {x.lower() for x in words}:
                words.append(user_words[i])
    sources = dict(base.get("sources") or {})
    sources["companies"] = companies or sources.get("companies") or []
    if isinstance(sources.get("arbeitsagentur"), dict):
        sources["arbeitsagentur"] = {**sources["arbeitsagentur"], "queries": words[:40] or
                                     sources["arbeitsagentur"].get("queries")}
    sources.update(flags)
    sources["email_alerts"] = {"enabled": False}         # mailboxes are personal, never read globally
    search = dict(base.get("search") or {})
    search["from_profile"] = False
    search["title_keywords"] = []                         # no title pre-filter here: `keep` below decides
    return Settings(config={**base, "sources": sources, "search": search}, profile={})


# --------------------------------------------------------------------------- 1. collect
def ad_language(title: str, description: str) -> str:
    """'de' for an ad written in German, else 'en' (the same rule that picks German CVs)."""
    from ..tailor import doc_language
    return doc_language({"title": title or "", "description": description or ""})


def country_of(location: str, searched: str) -> str:
    """The country a job is in: a job located in India is an India job, whichever search found it."""
    from ..region import INDIA_PLACES
    return "india" if INDIA_PLACES.search(location or "") else searched


GENDER = re.compile(r"\((?:[mwfdx]\s*/\s*){1,3}[mwfdx]\)|\(all genders?\)|\(gn\)|\(m/w/d\)|\*\w*|\bm/w/d\b|\bm/f/d\b",
                    re.I)
OFFICIAL = {"greenhouse", "lever", "ashby", "personio", "smartrecruiters", "workday", "successfactors", "recruitee",
            "teamtailor", "workable", "amazon"}       # the company's own careers site: its link is the one to keep


def dedupe_key(company: str, title: str, location: str) -> str:
    """'Acme GmbH' + 'Data Analyst (m/f/d)' + 'Berlin, Germany' -> 'acme|data analyst|berlin'."""
    from .importer import company_key, norm
    city = norm((location or "").split(",")[0].split("/")[0].split(";")[0])
    city = re.sub(r"\b(remote|hybrid|germany|deutschland)\b", "", city).strip() or "-"
    return f"{company_key(company)}|{norm(GENDER.sub(' ', title or ''))}|{city}"[:200]


FILL_PER_ROUND = 60
FILLABLE = {"workday", "greenhouse", "lever", "ashby", "personio", "workable", "smartrecruiters", "successfactors",
            "recruitee", "teamtailor", "email", "berlinstartupjobs", "arbeitnow", "databerlin", "hn"}


def fill_open_ad_texts(engine: Engine, session, limit: int = FILL_PER_ROUND) -> int:
    """Open jobs that only have a snippet of their ad (alert emails, careers sites read without each page):
    read the full ad, newest first, so skills, experience and German can be checked. Sites whose rules forbid
    automatic reading (englishjobs, Jooble, Adzuna) are never opened; those jobs stay marked 'not checked'."""
    from ..collectors import description_for, workday_description
    p, m = postings.c, matches.c
    with engine.connect() as conn:
        rows = conn.execute(select(p.uid, p.source, p.url, p.title, p.collected_at).distinct()
                            .join(matches, m.posting_uid == p.uid)
                            .where(and_(m.status.in_(["new", "prepared"]), p.closed.is_(False),
                                        func.length(func.coalesce(p.description, "")) <= 200,
                                        p.source.in_(sorted(FILLABLE))))
                            .order_by(p.collected_at.desc()).limit(limit)).all()
    filled = 0
    for r in rows:
        try:
            text = workday_description(session, r.url) if r.source == "workday" else description_for(session, r.url)
        except Exception as exc:
            log.debug("No ad text for %s: %s", r.url, exc)
            continue
        if len(text or "") > 200:
            with engine.begin() as conn:
                conn.execute(update(postings).where(postings.c.uid == r.uid).values(
                    description=text[:20000], language=ad_language(r.title, text)))
            filled += 1
    if filled:
        log.info("Read the full ad of %d open jobs", filled)
    return filled


def service_api_keys(engine: Engine, box) -> dict:
    """The job-API keys the admin saved (Adzuna, Jooble), decrypted; {} if none."""
    if box is None:
        return {}
    with engine.connect() as conn:
        sealed = conn.execute(select(service_settings.c.value).where(service_settings.c.name == "apikeys")).scalar()
    if not sealed:
        return {}
    try:
        return {k: v for k, v in json.loads(box.open(sealed)).items() if v}
    except Exception as exc:
        log.warning("Job-API keys could not be read: %s", exc)
        return {}


MERGED = [0]        # duplicates merged since the process started (for the search note)


def _better_ad(new: str, old: str) -> bool:
    """A longer text replaces the saved ad, but never a piece ('... we offer…') a whole ad an assistant has sent."""
    from ..models import is_snippet
    return len(new or "") > len(old or "") and not (is_snippet(new) and old and not is_snippet(old))


def save_postings(engine: Engine, jobs: list[Job], region: str) -> int:
    """Insert jobs not seen before; refresh last_seen (and a longer ad text) of known ones. Returns new ones."""
    if not jobs:
        return 0
    by_uid = {}
    for job in jobs:
        by_uid.setdefault(job.uid, job)
    new = 0
    uids = list(by_uid)
    with engine.begin() as conn:
        for start in range(0, len(uids), 500):
            chunk = uids[start:start + 500]
            known = {r.uid: r for r in conn.execute(
                select(postings.c.uid, postings.c.description).where(postings.c.uid.in_(chunk)))}
            for uid in chunk:
                job = by_uid[uid]
                if uid in known:
                    values = {"last_seen": now(), "closed": False}
                    if job.extra.get("via"):
                        values["via"] = str(job.extra["via"])[:40]
                    if _better_ad(job.description, known[uid].description):
                        values["description"] = job.description
                        values["language"] = ad_language(job.title, job.description)
                    conn.execute(update(postings).where(postings.c.uid == uid).values(**values))
                    continue
                key = dedupe_key(job.company, job.title, job.location)
                twin = conn.execute(select(postings.c.uid, postings.c.source, postings.c.sources, postings.c.description,
                                           postings.c.posted_at).where(and_(
                    postings.c.dedupe_key == key, postings.c.closed.is_(False)))).first() if job.company else None
                if twin:                                 # the same job from another site: one entry, all sources
                    merged = ",".join(dict.fromkeys([s for s in (twin.sources or twin.source or "").split(",") if s]
                                                    + [job.source]))
                    values = {"sources": merged, "last_seen": now()}
                    if job.source in OFFICIAL and twin.source not in OFFICIAL:
                        values.update(source=job.source, url=job.url, apply_url=job.apply_url or job.url)
                    if _better_ad(job.description, twin.description):
                        values.update(description=job.description, language=ad_language(job.title, job.description))
                    if job.posted_at and (not twin.posted_at or job.posted_at < twin.posted_at):
                        values["posted_at"] = job.posted_at     # the earliest date any site gives
                    conn.execute(update(postings).where(postings.c.uid == twin.uid).values(**values))
                    MERGED[0] += 1
                    continue
                conn.execute(insert(postings).values(
                    dedupe_key=key, sources=job.source, via=str(job.extra.get("via") or "")[:40],
                    uid=uid, source=job.source, external_id=job.external_id, company=job.company, title=job.title,
                    location=job.location, url=job.url, apply_url=job.apply_url, description=job.description,
                    posted_at=job.posted_at, remote=job.remote, region=country_of(job.location, region),
                    collected_at=now(),
                    last_seen=now(), closed=False, language=ad_language(job.title, job.description)))
                new += 1
    return new


MAILBOX = "mailbox"          # user_secrets name: {"address", "password"} of a Gmail account with job alerts


ALERTS_SEEN = "alerts_seen"  # user_secrets name: Message-IDs of job-alert emails already read (sealed JSON list)


def _alerts_seen(engine: Engine, box, user_id: str) -> set:
    import json
    with engine.connect() as conn:
        sealed = conn.execute(select(secrets_table.c.value).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == ALERTS_SEEN))).scalar()
    try:
        return set(json.loads(box.open(sealed))) if sealed else set()
    except Exception:
        return set()


def _alerts_seen_save(engine: Engine, box, user_id: str, ids: set) -> None:
    import json
    from sqlalchemy import delete
    keep = sorted(ids)[-3000:]                       # alert emails older than 2 days are not searched anyway
    with engine.begin() as conn:
        conn.execute(delete(secrets_table).where(and_(secrets_table.c.user_id == user_id,
                                                      secrets_table.c.name == ALERTS_SEEN)))
        conn.execute(insert(secrets_table).values(user_id=user_id, name=ALERTS_SEEN, value=box.seal(json.dumps(keep)),
                                                  hint=""))


def read_mailboxes(engine: Engine, box, people: list[dict], fetch=None, session=None, replies="default") -> dict:
    """Job-alert emails (LinkedIn, StepStone, Indeed, ...) from each user's OWN Gmail, read-only with an app
    password. One broken mailbox never stops the search. Returns {user_id: number of jobs}."""
    import json
    from ..collectors import fill_missing_descriptions
    from ..collectors.base import make_session
    if replies == "default":                                 # real mailboxes only: a test's fake reader gets none
        replies = None
        if fetch is None:
            from .replies import check as replies
    if fetch is None:
        from ..collectors.email_alerts import fetch
    out = {}
    for p in people:
        with engine.connect() as conn:
            sealed_boxes = conn.execute(select(secrets_table.c.value).where(and_(
                secrets_table.c.user_id == p["id"], secrets_table.c.name.like(MAILBOX + "%")))
                .order_by(secrets_table.c.name)).scalars().all()
        if not sealed_boxes:
            continue
        try:
            s = user_settings(p["profile_yaml"], p["config_yaml"])
            seen = _alerts_seen(engine, box, p["id"])
            cfg = {**(s.sources.get("email_alerts") or {}), "enabled": True, "_seen": seen, "_read_now": []}
            jobs = []
            for sealed in sealed_boxes:                     # every connected Gmail (up to 3)
                mailbox = json.loads(box.open(sealed))
                try:
                    jobs += fetch(cfg, mailbox["address"], mailbox["password"])
                except Exception as exc:                    # one broken mailbox never stops the others
                    log.warning("A mailbox of %s could not be read: %s", p["id"], type(exc).__name__)
                if p.get("role") == "admin" and replies is not None:   # Pocket: interview invites and rejections
                    try:
                        replies(engine, box, p["id"], mailbox["address"], mailbox["password"], cfg)
                    except Exception as exc:
                        log.warning("Replies in a mailbox of %s could not be read: %s", p["id"], type(exc).__name__)
            session = session or make_session()
            fill_missing_descriptions(session, jobs, limit=25)   # alert emails hold no ad text: read the job page
            regions = regions_of(p["region"])
            out[p["id"]] = sum(save_postings(engine, [j for j in jobs if region_of_job(j, regions) == r], r)
                               for r in regions)
            if cfg["_read_now"]:                            # saved: these emails are not read again next time
                _alerts_seen_save(engine, box, p["id"], seen | set(cfg["_read_now"]))
            log.info("Mailbox of %s: %d jobs, %d new", p["id"], len(jobs), out[p["id"]])
        except Exception as exc:
            log.warning("Mailbox of %s could not be read: %s", p["id"], type(exc).__name__)
            out[p["id"]] = -1
    return out


def run_collect(engine: Engine, collect=None, session=None, box=None, fetch_mail=None,
                check_expiry: bool = False) -> dict:
    """Search once per region for all users, store the jobs, then queue a match task for every user."""
    if collect is None:
        from ..collectors import collect_all as collect
    with engine.connect() as conn:
        people = active_users(conn)
    by_region: dict[str, list[tuple[dict, Settings]]] = {}
    for p in people:
        try:
            s = user_settings(p["profile_yaml"], p["config_yaml"])
        except yaml.YAMLError:
            continue
        for region in regions_of(p["region"]):              # a user can search Germany and India
            by_region.setdefault(region, []).append((p, for_region(s, region)))
    api_keys = service_api_keys(engine, box)
    result = {"users": len(people), "collected": 0, "new": 0, "took": {}}
    merged_before = MERGED[0]
    clock = time.monotonic()

    def lap(name: str) -> None:
        nonlocal clock
        result["took"][name] = round(time.monotonic() - clock)
        clock = time.monotonic()

    big_due = _big_boards_due(engine)                       # the ~180 searched big-company sites: every 2 hours
    result["big_sites"] = big_due
    from ..collectors.base import shared_reads
    with shared_reads():                                    # a careers site Germany read is not read again for India
        _collect_regions(engine, by_region, api_keys, collect, session, result, lap, big_due)
    if big_due:
        _big_boards_done(engine)
    try:
        result["texts_read"] = fill_open_ad_texts(engine, session)
    except Exception as exc:                                # never let this stop the search
        log.warning("Reading full ad texts failed: %s", exc)
    lap("ad texts")
    return _after_regions(engine, box, people, fetch_mail, session, result, lap, merged_before, check_expiry)


BIG_EVERY = 2 * 3600


def _big_boards_due(engine) -> bool:
    with engine.connect() as conn:
        last = conn.execute(select(service_settings.c.updated_at)
                            .where(service_settings.c.name == "big_boards_read")).scalar()
    return not last or now() - float(last) >= BIG_EVERY - 300       # a few minutes early is fine


def _big_boards_done(engine) -> None:
    with engine.begin() as conn:
        conn.execute(delete(service_settings).where(service_settings.c.name == "big_boards_read"))
        conn.execute(insert(service_settings).values(name="big_boards_read", value="", updated_at=now()))


def _collect_regions(engine, by_region, api_keys, collect, session, result, lap, big_due=True) -> None:
    from ..filters import quick_keep, title_matches
    for region, group in by_region.items():
        keeps = [quick_keep(s.search) for _, s in group]
        keep = lambda job: any(k(job) for k in keeps)      # noqa: E731  - wanted by at least one user
        searches = [s.search for _, s in group]
        merged = merged_settings([s for _, s in group], region)
        if api_keys:
            merged.config["sources"]["api_keys"] = api_keys
        if not big_due:
            merged.config["sources"]["skip_searched_boards"] = True
        # Like on the laptop: big careers sites open only the pages of roles somebody wants (titles first)
        merged.config["search"]["_title_ok"] = lambda job, _s=searches: any(not title_matches(job, x) for x in _s)
        jobs = [j for j in collect(merged, keep=keep, session=session) if keep(j)]
        result["collected"] += len(jobs)
        result["new"] += save_postings(engine, jobs, region)
        log.info("Collected %s: %d jobs for %d users", region, len(jobs), len(group))
        lap(region)


def _after_regions(engine, box, people, fetch_mail, session, result, lap, merged_before, check_expiry):
    if box is not None:
        mail = read_mailboxes(engine, box, people, fetch=fetch_mail, session=session)
        result["mail"] = sum(n for n in mail.values() if n > 0)
        lap("emails")
    if check_expiry:
        from .expiry import close_expired
        try:
            result["expired"] = close_expired(engine, session=session)
        except Exception as exc:                            # never let the check stop the search
            log.warning("Expiry check failed: %s", exc)
        lap("expiry check")
    result["merged"] = MERGED[0] - merged_before
    try:                                                    # what each source brought: for the admin page
        from ..collectors import LAST_STATS, feeds
        with engine.begin() as conn:
            conn.execute(delete(service_settings).where(service_settings.c.name == "coverage"))
            conn.execute(insert(service_settings).values(name="coverage", updated_at=now(), value=json.dumps(
                {"boards": LAST_STATS.get("boards", {}), "feeds": feeds.status(), "merged": result["merged"]})))
    except Exception as exc:
        log.warning("Coverage not saved: %s", exc)
    slot = int(now() // SLOT)
    with engine.begin() as conn:
        for p in people:
            enqueue(conn, "match", {}, p["id"], priority=3, dedupe_key=f"match:{p['id']}:{slot}")
    return result


# --------------------------------------------------------------------------- 2. match
def posting_uid(job: Job) -> str:
    """The job's ID as stored. Never recompute it: fields read back from the database can differ slightly
    (an empty job number, for example), which gave list entries pointing to no job at all."""
    return job.extra.get("posting_uid") or job.uid


def job_from_posting(row: dict) -> Job:
    job = Job(source=row["source"] or "", external_id=row["external_id"] or "", company=row["company"] or "",
               title=row["title"] or "", url=row["url"] or "", location=row["location"] or "",
               description=row["description"] or "", apply_url=row["apply_url"] or "",
               posted_at=row["posted_at"] or "", remote=bool(row["remote"]))
    if row.get("uid"):
        job.extra["posting_uid"] = row["uid"]
    return job


YEARS_RULE = re.compile(r"asks for \d+\+ years experience")


def run_match(engine: Engine, user_id: str) -> dict:
    """Score the postings this user has not seen yet. With an AI key the fit check reads the ads next and
    then queues the CVs (tailoring.queue_auto_cvs)."""
    from ..filters import filter_jobs
    with engine.connect() as conn:
        me = conn.execute(select(users.c.matched_upto, users.c.region, users.c.disabled,
                                 profiles.c.profile_yaml, profiles.c.config_yaml)
                          .join(profiles, profiles.c.user_id == users.c.id)
                          .where(users.c.id == user_id)).mappings().first()
        if not me or me["disabled"]:
            return {"skipped": True}
        rows = [dict(r) for r in conn.execute(
            select(postings).where(and_(postings.c.seq > me["matched_upto"],
                                        postings.c.region.in_(regions_of(me["region"])),
                                        postings.c.closed.is_(False),
                                        func.coalesce(postings.c.source, "") != "import"))   # someone's own applications
            .order_by(postings.c.seq).limit(MATCH_BATCH)).mappings()]
    if not rows:
        return {"scored": 0, "kept": 0}
    settings = user_settings(me["profile_yaml"], me["config_yaml"])
    search = settings.search
    kept, dropped = [], []
    for region in regions_of(me["region"]):                 # each region with its own rules (places, language)
        part = [job_from_posting(r) for r in rows if (r["region"] or "germany") == region]
        if part:
            k, d = filter_jobs(part, for_region(settings, region).search)
            kept += k
            dropped += d
    with engine.connect() as conn:
        ai_on = conn.execute(select(secrets_table.c.name).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).first() is not None
    if ai_on:          # "3 years" in a full ad is often a benefit, not a requirement: the AI reads the years instead;
        # a low keyword score is only a guess from the title and snippet: the ad is read and the AI decides
        for j in [j for j in dropped if (YEARS_RULE.match(j.excluded_reason or "") and len(j.description or "") >= 200)
                  or (j.excluded_reason or "").startswith("low match score")]:
            j.excluded_reason = ""
            dropped.remove(j)
            kept.append(j)
    kept.sort(key=lambda j: -j.score)
    worth = kept + [j for j in dropped if not j.excluded_reason.startswith(KEEP_DROPPED)]
    last_seq = rows[-1]["seq"]
    with engine.begin() as conn:
        have = {r[0] for r in conn.execute(select(matches.c.posting_uid).where(and_(
            matches.c.user_id == user_id, matches.c.posting_uid.in_([posting_uid(j) for j in worth]))))} if worth else set()
        for job in worth:
            if posting_uid(job) in have:
                continue
            conn.execute(insert(matches).values(
                user_id=user_id, posting_uid=posting_uid(job), score=job.score, excluded_reason=job.excluded_reason,
                matched_skills=",".join(job.matched_skills), german_required=job.german_required,
                status="skipped" if job.excluded_reason else "new", matched_at=now()))
        conn.execute(update(users).where(users.c.id == user_id).values(matched_upto=last_seq))
        more = len(rows) == MATCH_BATCH
        if more:                                            # a big backlog continues in the next task
            enqueue(conn, "match", {}, user_id, priority=4, dedupe_key=f"match:{user_id}:after:{last_seq}")
        has_key = conn.execute(select(secrets_table.c.name).where(and_(
            secrets_table.c.user_id == user_id, secrets_table.c.name == "ai_key"))).first()
        queued = 0
        if has_key and worth:                               # the AI reads the ads first; it queues the CVs
            enqueue(conn, "fitcheck", {}, user_id, priority=4, dedupe_key=f"fitcheck:{user_id}:{int(now() // 60)}")
    return {"scored": len(rows), "kept": len(kept), "tailor_queued": queued, "more": more}


# --------------------------------------------------------------------------- AI budget
def use_budget(engine: Engine, user_id: str, kind: str = "tailor", limit: int | None = None) -> bool:
    """Count one AI job against the user's daily limit. False when today's limit is reached."""
    today = date.today().isoformat()
    with engine.begin() as conn:
        if limit is None:
            limit = conn.execute(select(users.c.daily_tailor_limit).where(users.c.id == user_id)).scalar() or 0
        row = conn.execute(select(usage.c.count).where(and_(usage.c.user_id == user_id, usage.c.day == today,
                                                            usage.c.kind == kind))).first()
        used = row[0] if row else 0
        if used >= limit:
            return False
        if row:
            conn.execute(update(usage).where(and_(usage.c.user_id == user_id, usage.c.day == today,
                                                  usage.c.kind == kind, usage.c.count == used))
                         .values(count=used + 1))
        else:
            conn.execute(insert(usage).values(user_id=user_id, day=today, kind=kind, count=1))
    return True
