"""Similar tools: a tool the ad asks for that you do not have, but you use one that does the same job.

Your profile lists them once (only tools you really use, on the left):

    similar_tools:
      PostgreSQL: [Snowflake, Redshift, MySQL, SQL Server, Databricks SQL]
      Airflow: [Prefect, Dagster, Luigi, Azure Data Factory]

Then
  * the fit check counts "Snowflake required" as covered by PostgreSQL (the job is not skipped for it),
  * the CV shows "PostgreSQL (comparable to Snowflake)" - the ad's keyword is there for ATS filters, but it is
    never claimed as your own skill,
  * check_claims() makes sure the AI's summary, title and letter name no tool you do not have, except in an
    honest "comparable to / new to me / can learn" sentence.
"""
from __future__ import annotations

import json
import re

# Tool names the checker looks for in what the AI wrote (lower case). Your own tools are always allowed.
TOOL_VOCAB = {
    "snowflake", "redshift", "bigquery", "databricks", "synapse", "mysql", "sql server", "oracle", "postgresql",
    "postgres", "mongodb", "cassandra", "dynamodb", "elasticsearch", "clickhouse", "teradata", "hive", "presto",
    "trino", "spark", "pyspark", "hadoop", "flink", "beam", "kafka", "kinesis", "pub/sub", "rabbitmq",
    "airflow", "prefect", "dagster", "luigi", "azure data factory", "data factory", "nifi", "fivetran", "airbyte",
    "dbt", "dataform", "sqlmesh", "talend", "informatica", "ssis", "matillion",
    "tableau", "power bi", "looker", "looker studio", "qlik", "qlikview", "qlik sense", "superset", "metabase",
    "grafana", "excel", "sap", "sap bw", "sap hana", "salesforce", "hubspot",
    "aws", "azure", "gcp", "google cloud", "s3", "lambda", "ec2", "ecs", "eks", "emr", "glue", "athena",
    "docker", "kubernetes", "openshift", "terraform", "ansible", "jenkins", "github actions", "gitlab ci",
    "gitlab", "github", "bitbucket", "git", "jira", "confluence",
    "python", "r", "scala", "java", "javascript", "typescript", "go", "c#", "c++", "sql", "sas", "spss", "matlab",
    "pandas", "numpy", "scikit-learn", "sklearn", "tensorflow", "pytorch", "keras", "mlflow", "sagemaker",
    "vertex ai", "langchain", "llamaindex", "hugging face", "openai", "n8n", "zapier", "make",
}
# Words that make a sentence honest about a tool you do not have.
HEDGE = re.compile(r"comparable|similar|transferab|equivalent|new to|not yet|learn|pick(?:ing)? up|get up to speed|"
                   r"familiari[sz]|ramp|eager to|quick(?:ly)? to adopt|keen to|rather than|instead of|"
                   r"(?:have|has)(?:n't| not)(?: yet)? (?:used|worked)|no (?:direct|hands-on)|carry over|translat|"
                   r"apply (?:the same|these|this|my)|same (?:concepts|principles|patterns)|adapt|"
                   r"vergleichbar|ähnlich|übertragbar|einarbeiten|lernen|neu für|statt|anstelle", re.I)
# ... and it must stand right before the tool: "I built machine learning pipelines in Spark" or "I translate needs into
# Tableau dashboards" are claims, although they contain 'learn' and 'translat'.
HONEST = re.compile(r"(?:comparable (?:to|with)|similar to|equivalent (?:to|of)|vergleichbar mit|ähnlich (?:wie|zu)|rather than|"
                    r"instead of|statt|anstelle von|(?:have|has) not(?: yet)? (?:used|worked with)|haven't(?: yet)? "
                    r"(?:used|worked with)|noch nicht mit|new to|not yet|(?:can|could|will|would)(?: quickly)? (?:learn|pick up)|"
                    r"get up to speed (?:in|on|with)|productive in)\s+(?P<between>[^.!?;]{0,70})$", re.I)
_LINK = {"and", "or", "und", "oder", "with", "a", "the", "like", "tools", "such", "as", "e", "g", "wie", "z", "b"}
SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")
TRICKY = {"r", "go", "make", "word", "git", "sql", "excel", "lambda", "glue", "beam", "s3"}   # also normal words


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<![\w+#/]){re.escape(word)}(?![\w+#])", text, re.I) is not None


def profile_text(profile: dict) -> str:
    """Everything in the profile except the similar-tools list itself, lower case."""
    p = {k: v for k, v in (profile or {}).items() if k != "similar_tools"}
    return json.dumps(p, ensure_ascii=False, default=str).lower()


def similar_map(profile: dict) -> dict[str, list[str]]:
    """{'snowflake': ['PostgreSQL', 'BigQuery'], ...}: ad tool (lower case) -> your tools that are comparable.
    Only tools that are also somewhere else in your profile count on the left (no typo makes a claim)."""
    raw = (profile or {}).get("similar_tools") or {}
    mine = profile_text(profile)
    out: dict[str, list[str]] = {}
    if not isinstance(raw, dict):
        return out
    for have, alikes in raw.items():
        have = str(have).strip()
        if not have or not _has_word(mine, have.lower()):
            continue
        for a in (alikes if isinstance(alikes, list) else str(alikes).split(",")):
            a = _norm(str(a))
            if a and have not in out.setdefault(a, []):
                out[a].append(have)
    return out


def owned(profile: dict, tool: str) -> bool:
    return _has_word(profile_text(profile), _norm(tool))


# Normal parts of a tool: who builds Power BI reports works with DAX and Power Query. The AI marks them as missing when the
# profile only says "Power BI". Only things that come with the tool itself, no separate products (Fabric, Power Automate).
PARTS = {
    "power bi": ["dax", "power query", "power bi desktop", "power bi service", "semantic model", "semantic models",
                 "row-level security", "rls"],
    "excel": ["power query", "power pivot", "pivot table", "pivot tables", "pivot", "vlookup", "xlookup", "sumifs", "index-match"],
    "tableau": ["tableau desktop", "calculated fields", "lod expressions"],
    "airflow": ["dag", "dags"], "dbt": ["jinja", "dbt core", "dbt tests"], "docker": ["docker compose", "dockerfile", "dockerfiles"],
    "kubernetes": ["kubectl"], "postgresql": ["pl/pgsql", "psql"],
}
PART_NAMES = {p for parts in PARTS.values() for p in parts}
NOT_PARTS = {"microsoft fabric", "fabric", "power automate", "power apps", "power platform", "ssas", "vba"}
DEEP = re.compile(r"\badvanced\b|\bvery good\b|\bstrong\b|\bexpert|\bin-depth\b|\bdeep\b|\bproficien|\bextensive\b|\bexcellent\b|"
                  r"\bsehr gut|\bfundiert|\btiefgehend|\bumfassend|\bfortgeschritten|\bausgeprägt|\bsicher", re.I)
_DAX_INDEX = re.compile(r"\bDAX[- ]?(?:\d\d|konzern|unternehmen|index|compan|listed)", re.I)


def part_of_mine(requirement: str, profile: dict) -> list[str]:
    """Your tools that a missing requirement is a normal part of: 'DAX' -> ['Power BI']. Empty when it asks for deep
    knowledge ('DAX (very good)': only you can confirm that, by listing it) or also names a tool you do not have."""
    text = requirement or ""
    if DEEP.search(text) or _DAX_INDEX.search(text) or any(_has_word(text, t) for t in NOT_PARTS):
        return []
    named = [t for t in TOOL_VOCAB if t not in TRICKY and _has_word(text, t)]
    if any(not owned(profile, t) for t in named):
        return []
    mine = {tool for tool, parts in PARTS.items() if owned(profile, tool) and any(_has_word(text, p) for p in parts)}
    label = {"power bi": "Power BI", "postgresql": "PostgreSQL", "dbt": "dbt"}
    return sorted(label.get(t, t.title()) for t in mine)


def now_owned(requirement: str, profile: dict) -> bool:
    """True when every tool the requirement names ('GitHub', 'Git or GitHub') is in your profile now."""
    text = requirement or ""
    named = [t for t in TOOL_VOCAB | PART_NAMES | NOT_PARTS if t not in TRICKY and _has_word(text, t)]
    named = [t for t in named if not any(t != o and t in o and _has_word(text, o) for o in named)]
    if not named or _DAX_INDEX.search(text):
        return False
    if " or " in text.lower() or "/" in text:
        return any(owned(profile, t) for t in named)
    return all(owned(profile, t) for t in named)


def covered(requirement: str, profile: dict, smap: dict | None = None) -> list[tuple[str, list[str]]]:
    """For a requirement you lack ('Snowflake or Redshift'): [(ad tool, your similar tools)] when EVERY tool named in
    it is yours or covered by a similar one; [] when one of them is not (then it stays missing)."""
    smap = similar_map(profile) if smap is None else smap
    text = requirement or ""
    named = [t for t in set(TOOL_VOCAB) | set(smap) if t not in TRICKY and _has_word(text, t)]
    named = [t for t in named if not any(t != o and t in o and _has_word(text, o) for o in named)]  # "looker studio"
    if not named:
        return []
    pairs = []
    for t in named:
        if owned(profile, t):
            continue
        if t in smap:
            pairs.append((t, smap[t]))
        elif " or " in text.lower() or "/" in text or "," in text:     # one of several: another one may be yours
            continue
        else:
            return []
    if not pairs and not any(owned(profile, t) for t in named):
        return []
    return pairs


def pairs_in_ad(profile: dict, ad_text: str) -> list[tuple[str, list[str]]]:
    """Tools the ad names that you do not have but cover with a similar one, in the ad's own spelling."""
    smap = similar_map(profile)
    out = []
    for tool, mine in smap.items():
        if tool in TRICKY:                     # "make", "go": normal words in an ad, not the tools
            continue
        m = re.search(rf"(?<![\w+#/]){re.escape(tool)}(?![\w+#])", ad_text or "", re.I)
        if m and not owned(profile, tool):
            out.append((m.group(0), mine))
    return sorted(out, key=lambda p: p[0].lower())


def comparable_lines(pairs) -> list[str]:
    """'PostgreSQL, BigQuery (comparable to Snowflake, Redshift)' - one line per group of your tools."""
    groups: dict[tuple, list[str]] = {}
    for ad_tool, mine in pairs:
        groups.setdefault(tuple(mine), []).append(ad_tool)
    return [f"{', '.join(mine)} (comparable to {', '.join(ad)})" for mine, ad in groups.items()]


def _honest(sentence: str, tool: str) -> bool:
    """Every mention of the tool follows an honest word: 'PostgreSQL, comparable to Snowflake and Redshift'."""
    spots = [m.start() for m in re.finditer(rf"(?<![\w+#/]){re.escape(tool)}(?![\w+#])", sentence, re.I)]
    parts = {w for t in TOOL_VOCAB for w in re.findall(r"[\w+#]+", t)} | _LINK        # only other tools may stand between
    def ok(i):
        m = HONEST.search(sentence[:i])
        return bool(m) and all(w in parts for w in re.findall(r"[\w+#]+", m.group("between").lower()))
    return bool(spots) and all(ok(i) for i in spots)


def check_claims(texts: dict[str, str], profile: dict) -> list[str]:
    """Problems in what the AI wrote: a tool you do not have, named without an honest 'comparable / new to me /
    can learn' in the same sentence. texts: {"title": .., "summary": .., "letter": ..}. In the title no tool you
    lack may appear at all."""
    mine = profile_text(profile)
    found = []
    for where, text in texts.items():
        for sentence in SENTENCE.findall(text or ""):
            for tool in TOOL_VOCAB:
                if tool in TRICKY or not _has_word(sentence, tool) or _has_word(mine, tool):
                    continue
                if any(tool != o and tool in o and _has_word(sentence, o) for o in TOOL_VOCAB):
                    continue                                  # 'google cloud' covers 'cloud' words etc.
                if where != "title" and _honest(sentence, tool):
                    continue
                quote = " ".join(sentence.split())[:160]
                found.append(f"{where} names {tool} as if the candidate had it: \"{quote}\"")
    return sorted(set(found))


def keyword_report(requirements: list[dict], pairs, matched: list[str] | None = None) -> str:
    """'Ad keywords: 7 you have · 2 via similar tools (Snowflake, Dagster) · 1 missing (Spark)'.
    matched: your skills found in the ad text; counted when the AI returned no requirements list ('0 you have · 0
    missing' stood on 47 of 178 CVs that were tailored well)."""
    sim = [p[0] for p in pairs or []]
    reqs = [r for r in requirements or [] if isinstance(r, dict)]
    yes = [r for r in reqs if r.get("you_have") in ("yes", "partly")]
    missing = [r["requirement"] for r in reqs if r.get("you_have") == "no" and r.get("must_have")
               and not any(x.lower() in r["requirement"].lower() for x in sim)]
    if not reqs and matched is not None:
        parts = [f"{len(matched)} you have" + (f" ({', '.join(matched[:6])})" if matched else "")]
        return "Ad keywords: " + " · ".join(parts + ([f"{len(sim)} via similar tools ({', '.join(sim[:5])})"] if sim else []))
    parts = [f"{len(yes)} you have"]
    if sim:
        parts.append(f"{len(sim)} via similar tools ({', '.join(sim[:5])})")
    parts.append(f"{len(missing)} missing" + (f" ({', '.join(missing[:4])})" if missing else ""))
    return "Ad keywords: " + " · ".join(parts)
