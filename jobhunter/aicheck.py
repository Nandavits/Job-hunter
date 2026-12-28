"""AI check: Claude reads the WHOLE ad (any language, years in digits or words) against your profile.

Keyword lists can't know every tool or every way of writing "three years", so every job that passes
the quick filters is read by Claude once. The rule is strict:

  * every REQUIRED skill in the ad must be one you really have (profile.yaml: skills, experience,
    education) - otherwise the job is not shown;
  * nice-to-haves ("desirable", "ideally", "a plus", "von Vorteil", "wünschenswert") never hide a job;
  * "AWS, Azure or GCP" is one requirement: having any one of them is enough;
  * if the ad itself says you don't need to meet every requirement, missing ones don't hide the job;
  * the minimum years of experience and the German level come from the same reading.

Results are cached per job (data/ai-checks/<id>.json) and redone when the ad or your profile changes.
Without an API key Job Hunter keeps using the keyword check.
"""
from __future__ import annotations

import re

import hashlib
import json
import logging

from .config import DATA_DIR

log = logging.getLogger("jobhunter")
FOLDER = None                                    # default: data/ai-checks
MODEL = "claude-sonnet-5-5"                      # fit check: the careful model (Haiku made wrong skips)
KEY_MODEL = "claude-sonnet-5-5"                  # frozen in the fingerprint: checks made before the switch stay valid
CHECK_VERSION = 2                                # raise when the reading rules change: ads are read again
LEVELS = ["none", "A1", "A2", "B1", "B2", "C1", "C2"]

SYSTEM = """You check job ads against one candidate's profile, very strictly and honestly.
Read the whole ad, in whatever language it is written (German, English, ...). Numbers may be written as
words ("drei Jahre", "two to three years").

List every concrete requirement: tools, technologies, programming languages, platforms, methods
(e.g. A/B testing, data modelling), domain knowledge, degrees and certifications. NEVER list soft
skills (communication, teamwork, analytical thinking, ownership) and NEVER list spoken languages such
as German or English - report German only in german_level.
For each requirement:
- required: false only if the ad marks it optional (nice to have, desirable, ideally, a plus, preferred,
  von Vorteil, wünschenswert, idealerweise, gerne). Everything else the ad asks for is required: true.
- alternatives ("AWS, Azure or GCP", "Power BI or Tableau", "or similar") are ONE requirement;
  candidate_has is true if the candidate has any one of them.
- candidate_has: true only if the profile clearly shows it (skills list, experience bullets, education,
  certifications). A related but different tool is false (Metabase is not Tableau, PostgreSQL is not
  SQL Server/SSMS, GCP is not AWS). A degree requirement is met by a related degree the ad accepts.
  Judge like a fair recruiter, not a keyword matcher:
  * everyday working practices of the candidate's field are true when the profile shows that kind of
    work: agile ways of working, code reviews, documentation, testing your own pipelines, using AI tools
    (the candidate works in AI engineering), Git;
  * a degree covers its core subjects: an M.Sc. in Data Science covers statistics, hypothesis testing,
    machine learning fundamentals; a computer science degree covers programming fundamentals;
  * work the profile describes counts even if the ad uses other words (building an analytics layer with
    dbt on PostgreSQL IS data warehouse development; Airflow DAGs ARE orchestration).
  Specific tools, platforms and domain experience the profile does not show stay false.
min_years: the minimum years of professional experience the ad asks for (lowest number of a range;
"mindestens drei Jahre" = 3; "erste Berufserfahrung"/"first experience" = 0; "mehrjährige"/"mehrere Jahre"/
"several years"/"multi-year" experience = 3; "langjährige"/"many years"/"extensive" experience = 5; null if
not stated).
german_level: the German the ad asks for (none, A1..C2; "sehr gute/fließende/verhandlungssichere
Deutschkenntnisse", "Deutsch in Wort und Schrift" without a lower level, "very good/excellent/fluent/
business-fluent German", "sicher auf Deutsch kommunizieren", "sichere Deutschkenntnisse", "confident German",
"German mother tongue/native" = C1 (C2 only when it says C2 or native level); a stated level always wins over
such words ("fluent German (B2 or higher)" = B2), and a level stated for English is not the German level;
"gute Deutschkenntnisse"/"good German" = B2; German only "a plus"/"nice to have"/"von Vorteil" = none;
an ad written in German without saying = B2).
Eligibility: also list requirements about citizenship, work authorization, security clearance or where
the candidate must live or work (e.g. "U.S. citizen or Green Card", "must reside in the UK", "EU
citizenship", "Sicherheitsüberprüfung") with eligibility: true. The candidate lives in Germany with a
German work permit (no sponsorship needed) and is not an EU, US or UK citizen. Working in an office in
Germany (hybrid, on-site, "3 days a week in the Berlin office", relocating within Germany) is NOT an
eligibility problem: candidate_has true for those. The candidate also applies to jobs in India and can work
there: a job located in India is not an eligibility problem either.
all_required_needed: false only if the ad says applicants don't need to meet every requirement
("you don't need to tick every box", "nicht alle Anforderungen erfüllen").
Call the save_check tool."""

TOOL = {"name": "save_check", "description": "Save the result of checking the ad against the profile.",
        "input_schema": {"type": "object", "properties": {
            "requirements": {"type": "array", "items": {"type": "object", "properties": {
                "skill": {"type": "string"}, "required": {"type": "boolean"},
                "candidate_has": {"type": "boolean"},
                "eligibility": {"type": "boolean", "description": "true for citizenship, work permit, security clearance or where you must live"}},
                "required": ["skill", "required", "candidate_has"]}},
            "min_years": {"type": ["integer", "null"]},
            "german_level": {"type": "string", "enum": LEVELS},
            "all_required_needed": {"type": "boolean"}},
            "required": ["requirements", "min_years", "german_level", "all_required_needed"]}}


def _folder():
    return FOLDER or DATA_DIR / "ai-checks"


def _profile_text(profile: dict) -> dict:
    from .tailor import _profile_for_prompt
    p = _profile_for_prompt(profile)
    return {k: p.get(k) for k in ("default_title", "skills", "experience", "projects", "education",
                                  "certifications", "languages") if p.get(k)}


def key_for(job: dict, profile: dict) -> str:
    """Fingerprint of ad + profile: when it changes the ad is read again. The skills list is left out: adding or
    removing a tool must not pay for reading every ad again (verdict() counts newly listed tools for free)."""
    p = {k: v for k, v in _profile_text(profile).items() if k != "skills"}
    blob = json.dumps([job.get("title"), job.get("description"), p, KEY_MODEL, CHECK_VERSION, "k2"],
                      ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def legacy_key_for(job: dict, profile: dict) -> str:
    """The fingerprint used before 'k2' (it included the skills list)."""
    blob = json.dumps([job.get("title"), job.get("description"), _profile_text(profile), KEY_MODEL, CHECK_VERSION],
                      ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def has_check(uid: str) -> bool:
    """True when the AI has read this job's ad: its score then wins over the quick keyword score."""
    try:
        return (_folder() / f"{uid}.json").is_file()
    except Exception:
        return False


def cached(job: dict, profile: dict) -> dict | None:
    try:
        data = json.loads((_folder() / f"{job['uid']}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None
    return data if data.get("key") == key_for(job, profile) else None


def check(job: dict, profile: dict, api_key: str, model: str = "", client=None) -> dict | None:
    """Claude's reading of the ad (cached). None if there is no key or no ad text."""
    if len(job.get("description") or "") < 200 or not (api_key or client):
        return None
    hit = cached(job, profile)
    if hit:
        return hit
    data = read_ad(job, profile, api_key, model, client)
    if not data:
        return None
    data["key"] = key_for(job, profile)
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{job['uid']}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def read_ad(job: dict, profile: dict, api_key: str, model: str = "", client=None) -> dict | None:
    """One reading of the ad by the AI, no caching (the server keeps results in its database)."""
    if len(job.get("description") or "") < 200 or not (api_key or client):
        return None
    try:
        if client is None:
            from .llm import make_client
            client = make_client(api_key)
        ad = f"Title: {job.get('title')}\nCompany: {job.get('company')}\n\n{(job.get('description') or '')[:12000]}"
        messages = [{"role": "user", "content": f"<candidate_profile>\n{json.dumps(_profile_text(profile), ensure_ascii=False)}"
                                                f"\n</candidate_profile>\n\n<job_ad>\n{ad}\n</job_ad>"}]
        data = None
        for attempt in range(3):
            choice = {"type": "tool", "name": "save_check"} if attempt else {"type": "auto"}
            try:
                msg = client.messages.create(model=model or MODEL, max_tokens=3000, system=SYSTEM, tools=[TOOL],
                                             tool_choice=choice, messages=messages)
            except Exception:
                if attempt:
                    raise
                continue
            data = _parse(msg)
            if data:
                break
        if not data:
            log.info("AI check: no usable answer for %s", job.get("company"))
            return None
    except Exception as exc:
        log.warning("AI check failed for %s: %s", job.get("company"), exc)
        return None
    return data


def _parse(msg) -> dict | None:
    """The tool call's input, or JSON in the text; requirements sometimes come back as a JSON string."""
    data = next((dict(b.input) for b in msg.content if getattr(b, "type", "") == "tool_use"), None)
    if data is None:
        from .tailor import _extract_json
        try:
            data = _extract_json("".join(getattr(b, "text", "") for b in msg.content))
        except ValueError:
            return None
    reqs = data.get("requirements")
    if isinstance(reqs, str):
        try:
            reqs = json.loads(reqs)
        except ValueError:
            return None
    if not isinstance(reqs, list):
        return None
    data["requirements"] = [r for r in reqs if isinstance(r, dict) and r.get("skill")]
    data.setdefault("all_required_needed", True)
    data.setdefault("german_level", "none")
    data.setdefault("min_years", None)
    return data


# Everyday work tools and ways of working that a graduate picks up in the first weeks: when an ad lists them as
# required and the candidate lacks them, the job is NOT skipped for that (shown as "to learn"). Add your own with
# search: learnable_tools: [...]; switch off with  learnable_tools: []  plus  learnable_defaults: false.
LEARNABLE = ["jira", "confluence", "git", "github", "gitlab", "bitbucket", "slack", "microsoft teams", "ms teams",
             "notion", "trello", "asana", "miro", "sharepoint", "ms office", "microsoft office", "office 365",
             "microsoft 365", "m365", "outlook", "powerpoint", "word", "google workspace", "google sheets",
             "google docs", "postman", "swagger", "jupyter", "jupyter notebooks", "vs code", "visual studio code",
             "agile", "scrum", "kanban", "agile methods", "agile methodologies", "jira/confluence", "atlassian",
             "atlassian tools", "version control", "lucidchart", "draw.io", "visio"]
FILLER = re.compile(r"\b(experience|experienced|with|and|or|in|of|the|a|an|knowledge|familiarity|familiar|tools?|"
                    r"like|such|as|e\.?g\.?|using|use|working|work|basic|good|solid|similar|etc|methods?|"
                    r"methodolog(?:y|ies)|environments?|practices?|skills?|platforms?|suite|software|proficiency|"
                    r"understanding|frameworks?|kenntnisse|erfahrung|mit|und|oder|im|in der|umgang)\b|[^\w\s]", re.I)


def learnable(skill: str, search: dict | None = None) -> bool:
    """True when the requirement is only everyday tools / ways of working (Jira, Confluence, Git, Scrum ...)."""
    search = search or {}
    words = [w.lower() for w in (search.get("learnable_tools") or [])]
    if search.get("learnable_defaults", True):
        words += LEARNABLE
    if not words:
        return False
    text = (skill or "").lower()
    for w in sorted(set(words), key=len, reverse=True):          # longest first: "microsoft teams" before "teams"
        text = re.sub(rf"(?<![\w]){re.escape(w)}(?![\w])", " ", text)
    if text == (skill or "").lower():
        return False                                               # none of them in it
    return not FILLER.sub(" ", text).strip()


NOT_THE_AD = "AI check: no requirements found"
# "3 days a week in the Berlin office", "hybrid", "vor Ort in München": where to WORK in Germany is not a
# work-permit question (the candidate lives in Germany and can work on site or move within Germany)
OFFICE_ONLY = re.compile(r"office|hybrid|on[- ]?site|onsite|in[- ]person|presence|präsenz|vor ort|büro|"
                         r"days?\s*(?:a|per|/)\s*week|tage?\s*(?:pro|die)\s*woche|commut|relocat|umzug|"
                         r"berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|düsseldorf|germany|deutschland|"
                         r"india|bangalore|bengaluru|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram|noida|kolkata|"
                         r"ahmedabad|vadodara|coimbatore|kochi|job location|work location|based in",
                         re.I)


def verdict(result: dict, search: dict) -> dict:
    """{'skip': reason or '', 'score': 0-100, 'have': [...], 'missing': [...], 'optional_missing': [...]}."""
    reqs = [{**r, "candidate_has": True} if r.get("eligibility") and OFFICE_ONLY.search(str(r.get("skill") or ""))
            else r for r in (result.get("requirements") or [])]     # office days in Germany: the candidate can
    prof = search.get("_profile") or {}
    if prof:                                                       # a tool added to your profile since the ad was read
        from .similar import now_owned
        reqs = [{**r, "candidate_has": True} if not r.get("candidate_has") and not r.get("eligibility")
                and now_owned(r.get("skill", ""), prof) else r for r in reqs]
    required = [r for r in reqs if r.get("required")]
    optional = [r for r in reqs if not r.get("required")]
    have = [r["skill"] for r in reqs if r.get("candidate_has")]
    missing = [r["skill"] for r in required if not r.get("candidate_has")]
    to_learn = [m for m in missing if learnable(m, search)]       # Jira, Confluence ...: picked up on the job
    missing = [m for m in missing if m not in to_learn]
    parts = []                                                     # DAX asked, you use Power BI
    if missing and prof:
        from .similar import part_of_mine
        parts = [(m, tools) for m in missing if (tools := part_of_mine(m, prof))]
        missing = [m for m in missing if m not in [p for p, _ in parts]]
    similar = []                                                   # Snowflake asked, you use PostgreSQL
    if missing and prof.get("similar_tools"):
        from .similar import covered, similar_map
        smap = similar_map(prof)
        for m in list(missing):
            pairs = covered(m, prof, smap)
            if pairs:
                similar.append((m, sorted({t for _, mine in pairs for t in mine})))
                missing.remove(m)
    optional_missing = [r["skill"] for r in optional if not r.get("candidate_has")]
    years = result.get("min_years")
    max_years = search.get("max_years_experience")
    skip = ""
    if not required and not optional:                               # nothing to check: that text was not the ad
        skip = NOT_THE_AD + " (the text read was not the job ad)"
    allowed = int(search.get("ai_max_missing", 0) or 0)            # "show jobs missing 1 required skill"
    blocked = [r["skill"] for r in reqs if r.get("eligibility") and not r.get("candidate_has")
               and not OFFICE_ONLY.search(r.get("skill") or "")]        # office days / hybrid: fine in Germany
    if blocked:                                                     # citizenship / permit / must live elsewhere
        skip = "AI check: not eligible - " + ", ".join(blocked[:3])
    elif skip:
        pass
    elif len(missing) > allowed and result.get("all_required_needed", True):
        skip = "AI check: missing required " + ", ".join(missing[:6])
    elif (str(search.get("german_ads_up_to", "")).upper() in LEVELS and
          str(result.get("german_level") or "none") in LEVELS and
          LEVELS.index(str(result.get("german_level"))) > LEVELS.index(str(search.get("german_ads_up_to")).upper())):
        skip = f"AI check: needs German {result.get('german_level')}"
    elif years is not None and max_years is not None and years > max_years:
        skip = f"AI check: asks for {years}+ years experience"
    req_part = 70 * ((sum(1 for r in required if r.get("candidate_has")) + 0.5 * len(to_learn) + 0.75 * len(similar)
                      + 0.9 * len(parts))
                     / len(required)) if required else 50
    opt_part = 10 * (sum(1 for r in optional if r.get("candidate_has")) / len(optional)) if optional else 7
    years_part = 10 if years is None or max_years is None or years <= max_years else 0
    my_german = str(search.get("german_level", "A2")).upper()
    asked = str(result.get("german_level") or "none")
    german_gap = asked in LEVELS and my_german in LEVELS and LEVELS.index(asked) > LEVELS.index(my_german)
    score = round(req_part + opt_part + years_part + (2 if german_gap else 10))
    if german_gap:
        from .filters import GERMAN_CAP
        score = min(score, GERMAN_CAP.get(asked, 75))
    return {"skip": skip, "score": max(0, min(100, score)), "have": have, "missing": missing,
            "optional_missing": optional_missing, "to_learn": to_learn, "similar": similar, "parts": parts,
            "german": asked if german_gap else "",
            "years": years}


def summary(result: dict, search: dict) -> str:
    v = verdict(result, search)
    parts = [f"You have: {', '.join(v['have'][:8]) or 'none of the required skills'}"]
    parts.append(f"MISSING REQUIRED: {', '.join(v['missing'][:6])}" if v["missing"] else "All required skills: yes")
    if v.get("parts"):
        parts.append("Part of a tool you use: " + ", ".join(f"{m} ({', '.join(t)})" for m, t in v["parts"][:4]))
    if v.get("similar"):
        parts.append("Similar tools: " + "; ".join(f"{m} ← {', '.join(mine)}" for m, mine in v["similar"][:4]))
    if v.get("to_learn"):
        parts.append(f"Tools to learn on the job: {', '.join(v['to_learn'][:5])}")
    if v["optional_missing"]:
        parts.append(f"Nice to have, missing: {', '.join(v['optional_missing'][:5])}")
    if v["german"]:
        parts.append(f"Asks German {v['german']}")
    parts.append(f"Asks {v['years']} years" if v["years"] else "Years not stated" if v["years"] is None else
                 "No experience needed")
    return " · ".join(parts) + " (AI check)"


def apply_to_open_jobs(store, settings, limit: int = 80) -> int:
    """Check open jobs (new / prepared) now and hide the ones you don't fully match. Returns changes."""
    api_key = settings.env("ANTHROPIC_API_KEY")
    if not api_key:
        return 0
    search, profile = settings.search, settings.profile
    model = settings.env("ANTHROPIC_CHECK_MODEL", MODEL)
    changed = checked = 0
    rows = [r for r in store.list(limit=100_000, include_skipped=True)
            if r["status"] in ("new", "prepared")
            or (r["status"] == "skipped" and str(r.get("excluded_reason") or "").startswith("AI check"))]
    log.info("AI check: %d open jobs, model %s", len(rows), model)
    rows.sort(key=lambda r: cached(r, profile) is None)               # cached ones are free: first
    for row in rows:
        result = cached(row, profile)
        if result is None:
            if checked >= limit:
                continue
            checked += 1
            result = check(row, profile, api_key, model)
            if result is None:
                log.info("AI check: no result for %s - %s (ad text %d characters)", row.get("company"),
                         row.get("title"), len(row.get("description") or ""))
                continue
        v = verdict(result, search)
        if row["status"] == "skipped":                               # hidden by an earlier check
            if not v["skip"]:
                store.update(row["uid"], status="new", excluded_reason="", score=v["score"],
                             matched_skills=",".join(v["have"]))
                changed += 1
            elif v["skip"] != row.get("excluded_reason"):
                store.update(row["uid"], excluded_reason=v["skip"])
            continue
        if v["skip"]:
            store.update(row["uid"], status="skipped", excluded_reason=v["skip"])
            changed += 1
        elif v["score"] != row.get("score") or ",".join(v["have"]) != (row.get("matched_skills") or ""):
            store.update(row["uid"], score=v["score"], matched_skills=",".join(v["have"]))
            changed += 1
    if checked or changed:
        log.info("AI check: read %d ads, %d jobs updated", checked, changed)
    return changed
