"""Tailor the CV and write a cover letter for one job.

With ANTHROPIC_API_KEY set, Claude picks the CV title, rewrites the summary, orders bullets and
skills, and writes the cover letter — using ONLY facts from profile.yaml. Without a key a
rule-based fallback produces a decent (more generic) version, so the pipeline always works.
"""
from __future__ import annotations

import json
from pathlib import Path
import logging
import re
from dataclasses import dataclass, field

from .style import STYLE_RULES, problems, tidy

log = logging.getLogger("jobhunter")

# Tools that often appear in data job ads; used to name honest gaps in the fallback letter.
KNOWN_TOOLS = {"kubernetes": "Kubernetes", "bigquery": "BigQuery", "snowflake": "Snowflake",
               "databricks": "Databricks", "spark": "Spark", "kafka": "Kafka", "terraform": "Terraform",
               "aws": "AWS", "azure": "Azure", "gcp": "GCP", "google cloud": "Google Cloud",
               "dagster": "Dagster", "looker": "Looker", "fivetran": "Fivetran", "redshift": "Redshift",
               "scala": "Scala", "java": "Java", "flink": "Flink", "airbyte": "Airbyte",
               "posthog": "PostHog", "sqlmesh": "SQLMesh"}


def _skill_variants(skill: str) -> list[str]:
    """'Apache Airflow' -> ['apache airflow', 'airflow']; 'PostgreSQL' -> ['postgresql', 'postgres']."""
    base = skill.split(" (")[0].strip().lower()
    variants = {base}
    if base.startswith("apache "):
        variants.add(base[7:])
    if base == "postgresql":
        variants.add("postgres")
    if base.startswith("etl/elt"):
        variants.update({"etl", "elt"})
    return list(variants)


def _skill_in(text: str, skill: str) -> bool:
    return any(_has(text, v) for v in _skill_variants(skill))


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


@dataclass
class Tailoring:
    title: str
    summary: str
    bullet_order: dict[int, list[int]]
    skills_order: list[str]
    letter_paragraphs: list[str]
    fit_notes: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    engine: str = "fallback"
    skill_priority: list[str] = field(default_factory=list)   # your skills this ad asks for, listed first
    language: str = "en"                                       # "de": German CV and letter (German ad)
    texts: dict = field(default_factory=dict)                  # German versions: bullets, projects, skill groups
    rewrites: dict = field(default_factory=dict)               # "bullet.i.k" -> same fact in the ad's wording
    requirements: list = field(default_factory=list)           # what HR asks for, and whether you have it
    interview_tips: list = field(default_factory=list)         # how to talk about the gaps
    similar: list = field(default_factory=list)                # "PostgreSQL (comparable to Snowflake)" (made by code)
    keyword_report: str = ""                                    # "Ad keywords: 7 you have · 2 via similar tools ..."
    note: str = ""                                              # e.g. why the safe standard version was used

    def __post_init__(self) -> None:
        """The AI sometimes answers a paragraph or a skill as an object ({"text": ...}): keep plain text only."""
        def plain(x):
            if isinstance(x, dict):
                return str(next((x[k] for k in ("text", "paragraph", "content", "value", "name", "skill") if x.get(k)),
                                " ".join(str(v) for v in x.values() if isinstance(v, str))))
            return "" if x is None else str(x)
        self.letter_paragraphs = [p for p in (plain(x) for x in (self.letter_paragraphs or [])) if p.strip()]
        self.skills_order = [plain(x) for x in (self.skills_order or [])]
        self.skill_priority = [plain(x) for x in (self.skill_priority or [])]
        self.fit_notes = [plain(x) for x in (self.fit_notes or [])]
        self.gaps = [plain(x) for x in (self.gaps or [])]
        self.similar = [plain(x) for x in (self.similar or [])]
        self.title, self.summary = plain(self.title), plain(self.summary)


def doc_language(job: dict, cfg: dict | None = None) -> str:
    """German ad -> German documents, otherwise English. config.yaml: tailoring: document_language: auto|en|de"""
    choice = str(((cfg or {}).get("tailoring") or {}).get("document_language", "auto")).lower()
    if choice in ("en", "de"):
        return choice
    from .filters import german_title, written_in_german
    text = job.get("description") or ""
    if written_in_german(text):
        return "de"
    if len(re.findall(r"\w+", text)) < 60 and german_title(job.get("title") or ""):
        return "de"                       # only a short summary, but a German job title (m/w/d, Mitarbeiter ...)
    return "en"


def skills_in_ad(profile: dict, job_text: str) -> list[str]:
    """Every skill from your profile that the job ad mentions (exact profile wording)."""
    job_text = job_text.lower()
    return [s for cat in profile.get("skills", {}).values() for s in cat if _skill_in(job_text, s)]


# --------------------------------------------------------------------------- helpers
def _profile_text(profile: dict) -> str:
    return json.dumps({k: v for k, v in profile.items() if k != "similar_tools"}, ensure_ascii=False).lower()


def _has(text: str, word: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(word.lower())}(?![\w])", text) is not None


def _pick_title(job_title: str, default: str) -> str:
    t = job_title.lower()
    if "analytics engineer" in t:
        return "Analytics Engineer"
    if "data engineer" in t or "data platform" in t or "dataops" in t or "etl" in t:
        return "Data Engineer"
    if "automation" in t and ("bi" in t.split() or "business intelligence" in t):
        return "BI & Data Engineer"
    if "bi " in t or t.startswith("bi") or "business intelligence" in t:
        return "BI & Data Engineer"
    if "analyst" in t:
        return "Data Analyst"
    return default


# Words that appear in almost every data job ad and say nothing about fit.
COMMON_WORDS = set("""data with from that this team teams business requirements models model stakeholders
work working build built using used across into their your other within reporting analysis production
platform early flag translate partner maintain develop""".split())


def _bullet_scores(bullets: list[dict], job_text: str) -> list[int]:
    """Tags (tools/skills) count 3x; ordinary words count 1x; common words not at all."""
    scores = []
    for b in bullets:
        tags = {t.lower() for t in b.get("tags", [])}
        words = {w.lower() for w in re.findall(r"[A-Za-z][\w+.-]{3,}", b["text"])} - COMMON_WORDS - tags
        scores.append(3 * sum(_has(job_text, t) for t in tags) + sum(_has(job_text, w) for w in words))
    return scores


def gaps_for(job_text: str, profile: dict) -> list[str]:
    ptext = _profile_text(profile)
    return [name for key, name in KNOWN_TOOLS.items() if _has(job_text, key) and not _has(ptext, key)]


# --------------------------------------------------------------------------- fallback
def fallback(profile: dict, job: dict) -> Tailoring:
    job_text = f"{job.get('title', '')}\n{job.get('description', '')}".lower()
    order = {}
    for i, exp in enumerate(profile.get("experience", [])):
        scores = _bullet_scores(exp["bullets"], job_text)
        order[i] = sorted(range(len(exp["bullets"])), key=lambda k: (-scores[k], k))
        if i == 0 and order[i] and 0 in order[i]:  # keep the "ownership" bullet first
            order[i].remove(0)
            order[i].insert(0, 0)

    skills = profile.get("skills", {})
    def cat_score(cat):
        return sum(_skill_in(job_text, s) for s in skills[cat])
    skills_order = sorted(skills, key=lambda c: (-cat_score(c), list(skills).index(c)))

    matched = [s.split(" (")[0] for cat in skills.values() for s in cat if _skill_in(job_text, s)]
    matched = list(dict.fromkeys(m.replace("Apache ", "") for m in matched))[:5] or ["SQL", "dbt", "Airflow"]
    gaps = gaps_for(job_text, profile)
    from .similar import comparable_lines, pairs_in_ad
    alike = comparable_lines(pairs_in_ad(profile, f"{job.get('title', '')}\n{job.get('description', '')}"))[:2]

    company = job.get("company") or "your company"
    title = job.get("title") or "this"
    city = profile.get("personal", {}).get("city", "Berlin")

    def sentence(text: str) -> str:
        return text[0].lower() + text[1:] if text else text

    if not profile.get("experience"):                 # a student: studies and projects instead of a job
        edu = (profile.get("education") or [{}])[0]
        projects = [p for p in profile.get("projects") or [] if p.get("bullet")][:2]
        paragraphs = [
            f"I am applying for the {title} at {company}. I am studying {edu.get('degree', '')} at "
            f"{edu.get('school', '')}, and this internship fits what I am learning: {_join(matched)}.",
            " ".join(f"In my project {p['name']} ({p.get('stack', '')}), I {sentence(p['bullet']).rstrip('.')}."
                     for p in projects) or "In my course projects I work with these tools every week.",
            "I learn new tools quickly, I test my work carefully, and I ask questions early.",
            f"I am based in {city}. I would be glad to talk about the internship in an interview.",
        ]
        return Tailoring(
            title=_pick_title(job.get("title", ""), profile.get("default_title", "")),
            summary=profile.get("default_summary", "").strip(), bullet_order=order, skills_order=skills_order,
            letter_paragraphs=paragraphs, fit_notes=[f"Matched skills: {', '.join(matched)}"], gaps=gaps,
            skill_priority=skills_in_ad(profile, job_text))

    exps = profile.get("experience") or [{}]
    exp0 = exps[0]
    top = [exp0["bullets"][k]["text"] for k in order.get(0, [])[:3] if k < len(exp0.get("bullets") or [])]
    if len(top) >= 2:
        work = (f"In my current job at {exp0.get('company', '')} ({exp0.get('title', '')}), I "
                f"{sentence(top[0]).rstrip('.')}. I also {sentence(top[1]).rstrip('.')}." + (
                    f" In addition, I {sentence(top[2]).rstrip('.')}." if len(top) > 2 else ""))
    elif exp0.get("company"):                   # a profile without bullet points: say what we know
        work = (f"In my current role at {exp0.get('company', '')} ({exp0.get('title', '')})"
                + (f", I {sentence(top[0]).rstrip('.')}." if top else
                   ", I work with data every day and deliver results that people rely on."))
    else:
        work = "I work with data every day and deliver results that people rely on."

    paragraphs = [
        f"I am applying for the {title} position at {company}. My daily work is close to what "
        f"this role needs: {_join(matched)}.",
        work,
        "I check data against its sources before it reaches stakeholders, and I explain results "
        "in plain language to the people who use them." + (
            f" I work with {_join(alike)}." if alike else ""),
        f"I am based in {city}{', ' + _lower_first(profile['relocation'].rstrip('.')) + ',' if profile.get('relocation') else ''} "
        f"and I work in English. I would be glad to talk about the role in an interview.",
    ]
    return Tailoring(
        title=_pick_title(job.get("title", ""), profile.get("default_title", "")),
        summary=profile.get("default_summary", "").strip(),
        bullet_order=order,
        skills_order=skills_order,
        letter_paragraphs=paragraphs,
        fit_notes=[f"Matched skills: {', '.join(matched)}"],
        gaps=gaps,
        skill_priority=skills_in_ad(profile, job_text),
    )


# --------------------------------------------------------------------------- Claude
SYSTEM_PROMPT = """You tailor a candidate's CV and cover letter to one job ad.

Hard rules:
- Use ONLY facts in the candidate profile. Never invent tools, employers, numbers, degrees or results.
- You may reorder and rephrase.
- Never say how often a tool is used ("every day", "in daily use") unless the profile says so. Tools under
  "used_sometimes" are used now and then: name them, but never as daily work or as the main skill.
- THE LETTER SELLS WHAT FITS. Never write what the candidate has not done, does not know or lacks: no "main gap", no
  "I have not used ...", no "... is new to me", no "my closest work is ...", no comparison with the years asked for.
  The recruiter has the CV; leave a gap out silently and use the space for one more concrete result. Never claim the
  missing thing either. The only way to name a tool the candidate lacks is the comparable form below.
- The reader must never see how the letter was made: never mention that the ad (or its text) is short, cut off or
  gives few details, the job title as your source, a job alert, "my profile", or missing information. If the ad is
  short, write about the kind of work the role stands for and the candidate's results.
- Never raise a doubt about the location, relocation, remote work or start date.
- Mention the candidate's German level only if the ad asks for German; then state the real level once, plainly.
- Name every tool the ad asks for that the candidate really has in the summary or the letter, using
  the ad's own wording (e.g. "Postgres" if the ad says Postgres), so recruiters and ATS filters find it.
  Never list a tool the candidate does not have as a skill.
- SIMILAR TOOLS (given in <similar_tools>): the ad asks for a tool the candidate does not have, but the candidate
  uses a comparable one. You may name the ad's tool ONLY together with that honesty in the same sentence, e.g.
  "PostgreSQL and BigQuery (comparable to Snowflake)" in the summary, or in the letter "I build pipelines in Airflow,
  comparable to Dagster". In bullet_rewrites: add "(comparable to <ad tool>)" right
  after the candidate's own tool in the 2-3 bullets where that tool does the job the ad describes, e.g. "Built ELT
  pipelines in Airflow (comparable to Dagster) ...". Never write it as the candidate's own skill, never in the
  CV title. Learnable tools (Jira, Confluence, Scrum): only in the letter, as quick to pick up.
- The degree date: write "M.Sc. Data Science (December 2026)" or "finishing in December 2026", never the word
  "expected".
- CV title: short (2-4 words), close to the job title, and truthful for the candidate's experience.
- Summary: 55-85 words, third-person-free CV style (no "I"), leading with what this job cares about most.
- Cover letter: exactly 4 paragraphs, 230-320 words total, in English, no greeting or sign-off lines.
  Paragraph 1: why this role/company (specific to the ad). Paragraph 2: strongest matching evidence
  from the profile. Paragraph 3: a second, different piece of evidence for what this role needs. Paragraph 4:
  based in the candidate's city, works in English, wants to discuss.
- bullet_order: one entry per experience: {"experience": index, "order": bullet indices from most to least
  relevant}. Include every bullet index.
- bullet_rewrites: for the 6-8 MOST relevant bullets, the same bullet rephrased in the ad's vocabulary so a
  recruiter or ATS sees the match (ad says "ETL pipelines" -> say "ETL pipelines" for the candidate's data
  ingestion/transformation work). Keep EVERY fact and number exactly; never add a tool, method or result that is
  not already in that bullet or elsewhere in the profile. Same length or shorter. Skip bullets that already fit.
  RESULT FIRST: open each rewritten bullet with a strong verb and the result or number it already holds, then how
  it was done ("Cut a billing table by 46% by ..."), never with a duty ("Responsible for ..."). Do not undo a
  bullet that already opens this way. Show ownership the profile states ("built independently" -> "Own ..."),
  but never say led, managed or mentored unless the profile says it. Keep it natural: no keyword lists.
- requirements: what HR asks for, as 5-10 short items (one skill, tool, degree, language or experience each),
  must_have true for required ones and false for "nice to have"; you_have "yes", "partly" or "no" judged ONLY
  from the profile; evidence: where in the profile it shows (or what is missing), max 15 words.
- interview_tips: 2-4 short, honest tips for the interview, mainly how to answer questions about the gaps
  (adjacent experience, how fast the candidate can learn it), in the ad's language of the role.

""" + STYLE_RULES + """

Return the result by calling the save_tailoring tool."""

# A tool schema makes Claude return well-formed JSON (no broken quotes inside the letter).
TAILORING_TOOL = {
    "name": "save_tailoring",
    "description": "Save the tailored CV settings and cover letter.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "bullet_order": {"type": "array", "items": {"type": "object", "properties": {
                "experience": {"type": "integer"}, "order": {"type": "array", "items": {"type": "integer"}}},
                "required": ["experience", "order"]}},
            "bullet_rewrites": {"type": "array", "items": {"type": "object", "properties": {
                "experience": {"type": "integer"}, "bullet": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["experience", "bullet", "text"]}},
            "requirements": {"type": "array", "items": {"type": "object", "properties": {
                "requirement": {"type": "string"}, "must_have": {"type": "boolean"},
                "you_have": {"type": "string", "enum": ["yes", "partly", "no"]}, "evidence": {"type": "string"}},
                "required": ["requirement", "must_have", "you_have"]}},
            "interview_tips": {"type": "array", "items": {"type": "string"}},
            "skills_order": {"type": "array", "items": {"type": "string"}},
            "cover_letter": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 4},
            "fit_notes": {"type": "array", "items": {"type": "string"}},
            "gaps": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["title", "summary", "bullet_order", "skills_order", "cover_letter", "fit_notes", "gaps",
                     "requirements", "interview_tips"],
    },
}


def _profile_for_prompt(profile: dict) -> dict:
    from .config import normalize_profile
    normalize_profile(profile)
    p = {k: v for k, v in profile.items() if k not in ("personal", "answers", "similar_tools")}
    p["city"] = profile.get("personal", {}).get("city", "")
    p["relocation"] = profile.get("relocation", "")
    p["experience"] = [
        {**{k: v for k, v in e.items() if k != "bullets"},
         "bullets": {str(i): b["text"] for i, b in enumerate(e["bullets"])}}
        for e in profile.get("experience", [])
    ]
    return p


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def _lists_from_text(data: dict) -> dict:
    """Some models send a list field as JSON text ('[{"requirement": ...}]'): turn it back into a list."""
    out = dict(data)
    for k in ("requirements", "bullet_order", "bullet_rewrites", "interview_tips", "skills_order", "cover_letter",
              "fit_notes", "gaps"):
        v = out.get(k)
        if isinstance(v, str) and v.strip()[:1] in "[{":
            try:
                out[k] = json.loads(v)
            except ValueError:
                pass
    return out


def _validate(data: dict, profile: dict, base: Tailoring, similar: dict | None = None) -> Tailoring:
    data = _lists_from_text(data)
    raw_order = data.get("bullet_order") or {}
    if isinstance(raw_order, list):          # [{"experience": 0, "order": [2, 0, 1]}] (works with every AI)
        raw_order = {str(r.get("experience")): r.get("order") or [] for r in raw_order if isinstance(r, dict)}
    order = {}
    for i, exp in enumerate(profile.get("experience", [])):
        n = len(exp["bullets"])
        given = [int(x) for x in raw_order.get(str(i), []) if str(x).isdigit()]
        given = [x for x in dict.fromkeys(given) if 0 <= x < n]
        order[i] = given + [x for x in range(n) if x not in given]
    cats = list(profile.get("skills", {}))
    skills = [c for c in data.get("skills_order", []) if c in cats]
    skills += [c for c in cats if c not in skills]
    letter = [p.strip() for p in data.get("cover_letter", []) if isinstance(p, str) and p.strip()]
    return Tailoring(
        title=(data.get("title") or base.title).strip()[:60],
        summary=(data.get("summary") or base.summary).strip(),
        bullet_order=order,
        skills_order=skills,
        letter_paragraphs=letter if len(letter) >= 3 else base.letter_paragraphs,
        fit_notes=[str(x) for x in data.get("fit_notes", [])][:6],
        gaps=[str(x) for x in data.get("gaps", [])][:6],
        engine="claude" if len(letter) >= 3 else "claude (template letter)",
        skill_priority=base.skill_priority,
        rewrites=_safe_rewrites(data.get("bullet_rewrites") or [], profile, similar),
        requirements=_requirements(data.get("requirements") or []),
        interview_tips=[str(x).strip() for x in data.get("interview_tips") or [] if str(x).strip()][:4],
    )


TECHY = re.compile(r"[A-Za-z][A-Za-z0-9+#./\-]*")


def _profile_words(profile: dict) -> set[str]:
    own = {k: v for k, v in profile.items() if k != "similar_tools"}   # "similar to" tools are not yours
    return {w.lower().strip(".,;:()") for w in TECHY.findall(json.dumps(own, ensure_ascii=False))}


def _safe_rewrites(rows, profile: dict, similar: dict | None = None) -> dict:
    """Keep a rephrased bullet only if it has the same numbers and names no tool/term that is not already
    somewhere in your profile (so the ad's wording is used, but nothing you do not have is added). One exception:
    "(comparable to Snowflake)" right after a tool of yours that is listed as similar (similar: ad tool -> yours)."""
    from .similar import HEDGE
    known = _profile_words(profile)
    similar = {k.lower(): [m.lower() for m in v] for k, v in (similar or {}).items()}
    out = {}
    exps = profile.get("experience") or []
    for r in rows if isinstance(rows, list) else []:
        try:
            i, k, text = int(r["experience"]), int(r["bullet"]), str(r["text"]).strip()
            original = exps[i]["bullets"][k]["text"]
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not text or text == original or _numbers(text) != _numbers(original):
            continue
        if not (0.5 * len(original) <= len(text) <= 1.3 * len(original) + 20):
            continue
        new_terms = []
        for m in TECHY.finditer(text):
            w = m.group(0).strip(".,;:()")
            if not w or w.lower() in known:
                continue
            if w.lower() in similar and HEDGE.search(text) and \
                    any(mine in text.lower() for mine in similar[w.lower()]):
                continue                                  # "Airflow (comparable to Dagster)": honest and allowed
            starts_sentence = not text[:m.start()].strip() or text[:m.start()].rstrip()[-1:] in ".;:!?–-"
            looks_like_a_name = (any(c.isdigit() or c in "+#/" for c in w) or any(c.isupper() for c in w[1:])
                                 or (w[:1].isupper() and not starts_sentence))
            if looks_like_a_name:
                new_terms.append(w)
        if new_terms:
            log.info("Rephrased bullet not used (it names %s, which is not in your profile)", ", ".join(new_terms[:3]))
            continue
        out[f"bullet.{i}.{k}"] = tidy(text)
    return out


def _requirements(rows) -> list:
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and str(r.get("requirement", "")).strip():
            have = str(r.get("you_have", "no")).lower()
            out.append({"requirement": str(r["requirement"]).strip()[:80], "must_have": bool(r.get("must_have")),
                        "you_have": have if have in ("yes", "partly", "no") else "no",
                        "evidence": str(r.get("evidence", "")).strip()[:120]})
    return out[:10]


def fallback_de(profile: dict, job: dict) -> Tailoring:
    """German template letter (no AI key): the CV bullets stay in English, the rest is German."""
    base = fallback(profile, job)
    job_text = f"{job.get('title', '')} {job.get('description', '')}"
    matched = [s.split(" (")[0].replace("Apache ", "") for cat in profile.get("skills", {}).values()
               for s in cat if _skill_in(job_text.lower(), s)][:5] or ["SQL", "Python"]
    exp0 = (profile.get("experience") or [{}])[0]
    company = f"bei {job['company']}" if job.get("company") else "in Ihrem Unternehmen"
    city = profile.get("personal", {}).get("city", "")
    german = next((l for l in profile.get("languages", []) if re.search(r"german|deutsch", l, re.I)), "")
    base.letter_paragraphs = [
        f"mit großem Interesse habe ich Ihre Stellenanzeige als {job.get('title', '')} {company} gelesen. "
        f"Meine tägliche Arbeit passt gut zu dieser Rolle: {_join(matched).replace(' and ', ' und ')}.",
        f"Derzeit arbeite ich bei {exp0.get('company', '')} als {exp0.get('title', '')}. Dort baue und betreue ich "
        "Datenmodelle, Pipelines und Dashboards und prüfe Zahlen gegen ihre Quellen, bevor sie bei den "
        "Fachbereichen ankommen.",
        "Ich arbeite gründlich, erkläre Ergebnisse verständlich und arbeite mich schnell in neue Werkzeuge ein.",
        f"Ich lebe in {city}" + (" und spreche Deutsch" + (f" ({level.group(0)})" if (level := re.search(
            r"\b[ABC][12]\b", german)) else "") if german else "") +
        ". Über die Einladung zu einem persönlichen Gespräch freue ich mich.",
    ]
    base.language = "de"
    base.fit_notes = base.fit_notes + ["German letter from the template: no AI key, CV bullets stay in English."]
    return base


GERMAN_RULES = """
LANGUAGE: The job ad is German, so write title, summary and cover_letter in professional German
(the letter in first person, addressing the company formally; no greeting or sign-off lines; paragraph 1 must
start with a lowercase word because it follows "Sehr geehrte Damen und Herren,"). Paragraph 4: the candidate's city
and their real German level from the profile's languages (once, plainly, never claim more), and that they look forward
to an interview.
"""


def _numbers(text: str) -> list[str]:
    """The digits in a text (1,000 / 1.000 and 3.5 / 3,5 count as the same)."""
    return sorted(re.findall(r"\d+", text or ""))


def cv_texts(profile: dict) -> dict:
    """Every English text of the CV that a German CV needs in German, by id."""
    out = {}
    for i, exp in enumerate(profile.get("experience") or []):
        out[f"title.{i}"] = exp.get("title", "")
        for k, b in enumerate(exp.get("bullets") or []):
            out[f"bullet.{i}.{k}"] = b["text"] if isinstance(b, dict) else str(b)
    for proj in profile.get("projects") or []:
        out[f"project.{proj.get('name', '')}"] = proj.get("bullet", "")
        for k, extra in enumerate(proj.get("more") or []):
            out[f"project_more.{proj.get('name', '')}.{k}"] = str(extra)
    for cat in profile.get("skills") or {}:
        out[f"skill_group.{cat}"] = cat
    for i, edu in enumerate(profile.get("education") or []):
        out[f"degree.{i}"] = edu.get("degree", "")
        if edu.get("details"):
            out[f"edu_details.{i}"] = str(edu["details"])
        if edu.get("grade"):
            out[f"grade.{i}"] = str(edu["grade"])
    for i, item in enumerate(profile.get("achievements") or []):
        out[f"achievement.{i}"] = str(item)
    for i, item in enumerate(profile.get("certifications") or []):
        out[f"certification.{i}"] = str(item)
    return {k: v for k, v in out.items() if str(v).strip()}


TRANSLATE_TOOL = {
    "name": "save_translations",
    "description": "Save the German versions of the CV texts.",
    "input_schema": {"type": "object", "properties": {"translations": {
        "type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "german": {"type": "string"}}, "required": ["id", "german"]}}},
        "required": ["translations"]},
}

TRANSLATE_PROMPT = """Translate CV texts from English into natural, professional German as used in a German Lebenslauf.
Rules: keep every fact, number, percentage, company, product, university and tool name exactly (tool names stay in
English: dbt, Airflow, SQL, Power BI, Python ...). Bullet points: short German CV style ("Aufbau von ...",
"Entwicklung ..." or verb in past/present tense), no "ich". Job titles: the usual German title, keep English titles
that are common in Germany (Data Engineer stays Data Engineer; Working Student -> Werkstudent). Degree names: the
German name with the field (M.Sc. Data Science stays; Bachelor of Technology -> Bachelor of Technology (B.Tech.)).
Return EVERY id exactly once with the save_translations tool."""

TRANSLATION_CACHE = Path("data") / "cv-translations-de.json"


def _load_cache() -> dict:
    try:
        return json.loads(TRANSLATION_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def german_cv_texts(profile: dict, client=None, model: str = "claude-sonnet-5-5", api_key: str = "") -> dict:
    """German version of every CV text ({id: German}). Each English text is translated once and remembered
    (data/cv-translations-de.json); a translation that lost or changed a number is not used."""
    english = cv_texts(profile)
    cache = _load_cache()
    todo = {k: v for k, v in english.items() if v not in cache}
    if todo and (client or api_key):
        try:
            if client is None:
                from .llm import make_client
                client = make_client(api_key)
            items = list(todo.items())
            for start in range(0, len(items), 40):           # long CVs in parts
                part = dict(items[start:start + 40])
                msg = client.messages.create(
                    model=model, max_tokens=6000, system=TRANSLATE_PROMPT, tools=[TRANSLATE_TOOL],
                    tool_choice={"type": "auto"},
                    messages=[{"role": "user", "content": json.dumps(part, ensure_ascii=False, indent=1)}])
                data = next((dict(b.input) for b in msg.content if getattr(b, "type", "") == "tool_use"), None)
                if data is None:
                    try:
                        data = _extract_json("".join(getattr(b, "text", "") for b in msg.content))
                    except ValueError:
                        data = {}
                rows = data.get("translations") or []
                if isinstance(rows, dict):                        # {"id": "German"} also accepted
                    rows = [{"id": k, "german": v} for k, v in rows.items()]
                for row in rows:
                    key, german = str(row.get("id", "")), row.get("german")
                    if key in part and isinstance(german, str) and german.strip() and \
                            _numbers(german) == _numbers(part[key]):
                        cache[part[key]] = tidy(german.strip())
            TRANSLATION_CACHE.parent.mkdir(parents=True, exist_ok=True)
            TRANSLATION_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as exc:                                  # no translation: those texts stay English
            log.warning("German CV translation failed: %s", exc)
    return {k: cache[v] for k, v in english.items() if v in cache}


MIN_LETTER_WORDS = 110


def _repair(result: Tailoring, base: Tailoring, profile: dict, asks_german: bool) -> None:
    """The AI kept a sentence it was told to leave out: take out only that. The tailored CV stays; before, one such
    sentence in the letter replaced the whole CV by the standard one."""
    from .letter import strip_weak
    from .similar import check_claims
    notes = []
    if check_claims({"title": result.title}, profile):
        result.title = base.title
    if check_claims({"summary": result.summary}, profile):
        result.summary = base.summary
        notes.append("summary")
    kept = strip_weak(result.letter_paragraphs, asks_german, also=lambda s: bool(check_claims({"letter": s}, profile)))
    if len(kept) >= 3 and sum(len(p.split()) for p in kept) >= MIN_LETTER_WORDS:
        result.letter_paragraphs = kept
    else:
        result.letter_paragraphs = base.letter_paragraphs
        notes.append("letter")
    if notes:
        result.note = f"Standard {' and '.join(notes)} used: the AI's text named a tool you do not have or a gap"


def tailor(profile: dict, job: dict, api_key: str = "", model: str = "claude-sonnet-5-5",
           client=None, language: str = "en") -> Tailoring:
    from .config import normalize_profile
    normalize_profile(profile)
    base = fallback_de(profile, job) if language == "de" else fallback(profile, job)
    from .similar import check_claims, comparable_lines, keyword_report, pairs_in_ad
    pairs = pairs_in_ad(profile, f"{job.get('title', '')}\n{job.get('description', '')}")
    base.similar = comparable_lines(pairs)
    base.keyword_report = keyword_report(base.requirements, pairs, base.skill_priority)
    from .filters import german_ask
    from .letter import weak_sentences
    asks_german = language == "de" or bool(german_ask(job.get("title") or "", job.get("description") or "")[0])
    if not (api_key or client):
        return base
    try:
        if client is None:
            from .llm import make_client
            client = make_client(api_key)
        ad = f"Company: {job.get('company')}\nTitle: {job.get('title')}\nLocation: {job.get('location')}\n\n" \
             f"{(job.get('description') or '')[:9000]}"
        try:                                  # RAG: what you wrote for similar jobs, and whether it got interviews
            from .rag import examples_for_prompt
            history = examples_for_prompt(job)
        except Exception as exc:
            log.debug("No past applications for the prompt: %s", exc)
            history = ""
        try:                                  # agent: verified facts about the company
            from .agent import for_prompt as research_for_prompt
            history = research_for_prompt(job) + history
        except Exception as exc:
            log.debug("No company research for the prompt: %s", exc)
        messages = [{"role": "user", "content":
                     f"<candidate_profile>\n{json.dumps(_profile_for_prompt(profile), ensure_ascii=False, indent=1)}"
                     f"\n</candidate_profile>\n\n<job_ad>\n{ad}\n</job_ad>"
                     + ("\n\n<similar_tools>\n" + "\n".join(f"The ad's {t}: the candidate has {', '.join(m)}"
                                                         for t, m in pairs) + "\n</similar_tools>" if pairs else "")
                     + (f"\n\n<history>{history}\n</history>" if history else "")}]
        result = None
        earlier_reqs, earlier_tips = [], []
        for attempt in range(3):             # retry if no result came back, or AI phrases slipped in
            system = SYSTEM_PROMPT.replace("in English, no greeting", "no greeting") + \
                (GERMAN_RULES if language == "de" else "")
            msg = client.messages.create(model=model, max_tokens=4000,
                                         system=system, tools=[TAILORING_TOOL],
                                         tool_choice={"type": "auto"},   # forcing a tool is not supported by every model
                                         messages=messages)
            data = next((dict(b.input) for b in msg.content if getattr(b, "type", "") == "tool_use"), None)
            if data is None:
                try:
                    data = _extract_json("".join(getattr(b, "text", "") for b in msg.content))
                except ValueError:
                    if attempt == 2:
                        raise
                    messages = messages + [{"role": "assistant", "content": msg.content},
                                           {"role": "user", "content": "Call the save_tailoring tool with the result now."}]
                    continue
            result = _validate(data, profile, base, {t: m for t, m in pairs})
            if not result.requirements and earlier_reqs:   # a rewrite often leaves out what was right before
                result.requirements = earlier_reqs
            if not result.interview_tips and earlier_tips:
                result.interview_tips = earlier_tips
            earlier_reqs, earlier_tips = result.requirements or earlier_reqs, result.interview_tips or earlier_tips
            if language == "de":
                result.language = "de"
            found = problems(" ".join([result.summary, *result.letter_paragraphs]))
            claims = check_claims({"title": result.title, "summary": result.summary,
                                   "letter": "\n".join(result.letter_paragraphs)}, profile)
            weak = weak_sentences(result.letter_paragraphs, asks_german)
            found = found + claims + [f'"{s[:140]}" ({why}: leave it out, write about what fits)' for why, s in weak[:6]]
            if result.engine != "claude":
                found = found + ["(the cover_letter field was missing: return all 4 paragraphs)"]
            if (claims or weak) and attempt >= 2:    # third time still there: take out just those sentences
                _repair(result, base, profile, asks_german)
                break
            if not found or attempt == 2:
                break
            log.info("Rewriting letter for %s without: %s", job.get("company"), ", ".join(found))
            messages = messages + [
                {"role": "assistant", "content": msg.content},
                *([{"role": "user", "content": [{"type": "tool_result", "tool_use_id": b.id,
                                                 "content": "Rejected: " + ", ".join(found) +
                                                 ". Rewrite everything plainly with facts only. A tool the candidate "
                                                 "does not have may appear ONLY in the comparable form, e.g. 'I work "
                                                 "with PostgreSQL, comparable to Snowflake'; otherwise do not name "
                                                 "it. Do not write what the candidate has not done. Then call the "
                                                 "tool again."}
                                                for b in msg.content if getattr(b, "type", "") == "tool_use"]}]
                  if any(getattr(b, "type", "") == "tool_use" for b in msg.content) else
                  [{"role": "user", "content": "Rewrite without these phrases: " + ", ".join(found)}]),
            ]
        if language == "de":
            result.texts = german_cv_texts(profile, client=client, model=model)
        result.summary = tidy(result.summary)
        result.letter_paragraphs = [tidy(p) for p in result.letter_paragraphs]
        from .letter import calm_frequency
        calm_frequency(result, profile)
        result.similar = comparable_lines(pairs)
        result.keyword_report = keyword_report(result.requirements, pairs, base.skill_priority)
        return result
    except Exception as exc:
        log.warning("AI tailoring failed (%s); using rule-based version", exc)
        return base
