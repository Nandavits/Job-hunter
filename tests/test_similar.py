"""Similar tools: counted in the fit check, shown honestly on the CV, and never claimed by the AI."""
import pytest
from types import SimpleNamespace

import yaml

from jobhunter.config import ROOT
from jobhunter.similar import check_claims, comparable_lines, covered, keyword_report, pairs_in_ad, similar_map


def profile():
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    first = list(prof["skills"])[0]
    prof["skills"][first] = list(prof["skills"][first]) + ["PostgreSQL", "Apache Airflow", "BigQuery"]
    prof["similar_tools"] = {"PostgreSQL": ["Snowflake", "Redshift"], "BigQuery": ["Snowflake"],
                             "Airflow": ["Dagster", "Prefect"], "Spark": ["Flink"]}     # Spark: not yours, ignored
    return prof


def test_only_your_own_tools_count_as_similar():
    smap = similar_map(profile())
    assert smap["snowflake"] == ["PostgreSQL", "BigQuery"] and "flink" not in smap
    p = profile()
    assert covered("Snowflake", p) and covered("Cloud data warehouse (Snowflake, BigQuery or Redshift)", p)
    assert covered("Spark", p) == [] and covered("Snowflake and Spark", p) == [] and covered("AWS", p) == []
    pairs = pairs_in_ad(p, "We use Snowflake and Dagster daily. Spark is a plus.")
    assert [t for t, _ in pairs] == ["Dagster", "Snowflake"]
    assert comparable_lines(pairs) == ["Apache Airflow (comparable to Dagster)",
                                       "PostgreSQL, BigQuery (comparable to Snowflake)"] or \
        "PostgreSQL, BigQuery (comparable to Snowflake)" in comparable_lines(pairs)


def test_the_checker_catches_claimed_tools():
    p = profile()
    bad = check_claims({"title": "Snowflake Data Engineer", "summary": "Skilled in Snowflake and dbt.",
                        "letter": "I know Spark well."}, p)
    assert len(bad) == 3 and any('"I know Spark well."' in b for b in bad)
    ok = check_claims({"title": "Data Engineer", "summary": "PostgreSQL and BigQuery (comparable to Snowflake).",
                       "letter": "I run Airflow daily and can learn Dagster quickly. I use PostgreSQL."}, p)
    assert ok == []


def test_fit_check_counts_a_similar_tool():
    from jobhunter.aicheck import summary, verdict
    p = profile()
    result = {"requirements": [{"skill": "Python", "required": True, "candidate_has": True},
                               {"skill": "Snowflake", "required": True, "candidate_has": False}],
              "min_years": 1, "german_level": "none"}
    search = {"max_years_experience": 2, "_profile": p}
    v = verdict(result, search)
    assert not v["skip"] and v["similar"] == [("Snowflake", ["BigQuery", "PostgreSQL"])]
    assert "Similar tools: Snowflake ← BigQuery, PostgreSQL" in summary(result, search)
    spark = {**result, "requirements": result["requirements"][:1] + [{"skill": "Spark", "required": True,
                                                                      "candidate_has": False}]}
    assert verdict(spark, search)["skip"]                         # nothing similar: still missing


def test_keyword_report():
    reqs = [{"requirement": "Python", "must_have": True, "you_have": "yes"},
            {"requirement": "Snowflake", "must_have": True, "you_have": "no"},
            {"requirement": "Spark", "must_have": True, "you_have": "no"}]
    assert keyword_report(reqs, [("Snowflake", ["PostgreSQL"])]) == \
        "Ad keywords: 1 you have · 1 via similar tools (Snowflake) · 1 missing (Spark)"


class SeqClient:
    """Answers the tailoring call with the given payloads, one per call."""
    def __init__(self, payloads):
        self.payloads, self.calls = list(payloads), 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls += 1
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id=str(self.calls), input=self.payloads.pop(0))])


def payload(summary, letter_extra=""):
    return {"title": "Data Engineer", "summary": summary, "bullet_order": [], "skills_order": [],
            "cover_letter": ["Your data platform team builds the pipelines I enjoy building.",
                             "At my current job I build dbt models on PostgreSQL and run them with Airflow." + letter_extra,
                             "I learn new tools fast and document my work well.",
                             "I live in Berlin, work in English and would like to talk."],
            "requirements": [{"requirement": "Snowflake", "must_have": True, "you_have": "no", "evidence": "x"}]}


JOB = {"title": "Data Engineer", "company": "Acme", "location": "Berlin",
       "description": "You build pipelines in Snowflake with dbt and Python. " * 5}


def test_tailoring_rewrites_a_claim_then_keeps_the_honest_version():
    from jobhunter.tailor import tailor
    client = SeqClient([payload("Data engineer skilled in Snowflake, dbt and Python."),
                        payload("Data engineer: dbt, Python, PostgreSQL and BigQuery (comparable to Snowflake).")])
    t = tailor(profile(), JOB, client=client)
    assert client.calls == 2 and "comparable to Snowflake" in t.summary and not t.note
    assert t.similar == ["PostgreSQL, BigQuery (comparable to Snowflake)"]
    assert t.keyword_report.startswith("Ad keywords:") and "via similar tools (Snowflake)" in t.keyword_report


def test_tailoring_falls_back_to_the_safe_cv_when_the_ai_keeps_claiming():
    from jobhunter.tailor import tailor
    client = SeqClient([payload("Skilled in Snowflake."), payload("Expert in Snowflake."), payload("Snowflake pro.")])
    t = tailor(profile(), JOB, client=client)
    assert t.note.startswith("Standard summary") and "snowflake" not in t.summary.lower()
    assert t.similar == ["PostgreSQL, BigQuery (comparable to Snowflake)"]


def test_cv_shows_comparable_experience(tmp_path):
    from docx import Document
    from jobhunter.documents import build_cv
    from jobhunter.tailor import Tailoring
    p = profile()
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(p["skills"]),
                  letter_paragraphs=["a"], similar=["PostgreSQL, BigQuery (comparable to Snowflake)"])
    build_cv(p, t, tmp_path / "cv.docx")
    text = "\n".join(x.text for x in Document(tmp_path / "cv.docx").paragraphs)
    assert "Comparable experience: PostgreSQL, BigQuery (comparable to Snowflake)" in text


def test_honest_wording_passes_and_normal_words_are_not_tools():
    p = profile()
    assert check_claims({"letter": "I run my pipelines on BigQuery rather than AWS. I have not used Snowflake yet, "
                                   "but I model data in PostgreSQL every day."}, p) == []
    assert check_claims({"letter": "I know Snowflake well."}, p)
    p["similar_tools"]["n8n"] = ["Zapier", "Make"]
    p["skills"][list(p["skills"])[0]].append("n8n")
    assert [t for t, _ in pairs_in_ad(p, "We make great things with Snowflake.")] == ["Snowflake"]


def test_lists_sent_as_text_are_read():
    import json
    from jobhunter.tailor import tailor
    p = payload("Data engineer: dbt, Python and PostgreSQL (comparable to Snowflake).")
    p["requirements"] = json.dumps([{"requirement": "Python", "must_have": True, "you_have": "yes", "evidence": "x"},
                                    {"requirement": "Snowflake", "must_have": True, "you_have": "no", "evidence": "x"}])
    t = tailor(profile(), JOB, client=SeqClient([p]))
    assert len(t.requirements) == 2 and t.keyword_report.startswith("Ad keywords: 1 you have")


def test_a_rewrite_keeps_the_requirements_from_the_first_answer():
    from jobhunter.tailor import tailor
    first = payload("Skilled in Snowflake.")
    first["requirements"] = [{"requirement": "Python", "must_have": True, "you_have": "yes", "evidence": "x"}]
    second = payload("dbt and PostgreSQL (comparable to Snowflake).")
    second["requirements"] = []
    t = tailor(profile(), JOB, client=SeqClient([first, second]))
    assert "comparable to Snowflake" in t.summary and t.keyword_report.startswith("Ad keywords: 1 you have")


def test_bullets_may_say_comparable_to_but_never_claim_the_tool():
    from jobhunter.tailor import _safe_rewrites
    p = profile()
    i, k, text = next((i, k, b["text"]) for i, e in enumerate(p["experience"]) for k, b in enumerate(e["bullets"])
                      if "PostgreSQL" in b["text"])
    honest = text.replace("PostgreSQL", "PostgreSQL (comparable to Snowflake)", 1)
    claim = text.replace("PostgreSQL", "Snowflake", 1)
    sim = {"Snowflake": ["PostgreSQL", "BigQuery"]}
    assert _safe_rewrites([{"experience": i, "bullet": k, "text": honest}], p, sim) == {f"bullet.{i}.{k}": honest} \
        or "comparable to Snowflake" in list(_safe_rewrites([{"experience": i, "bullet": k, "text": honest}], p, sim).values())[0]
    assert _safe_rewrites([{"experience": i, "bullet": k, "text": claim}], p, sim) == {}
    assert _safe_rewrites([{"experience": i, "bullet": k, "text": honest}], p, {}) == {}     # not listed as similar


def test_the_similar_list_is_never_read_as_your_skills():
    from jobhunter.tailor import _profile_for_prompt, _profile_words
    p = profile()
    assert "snowflake" not in _profile_words(p) and "similar_tools" not in _profile_for_prompt(p)


def test_muse_is_told_in_every_answer_that_similar_tools_jobs_are_fits():
    from jobhunter.multiuser.mcp import SIMILAR_HINT, _has_similar, _line
    row = {"posting_uid": "abcdef1234567", "title": "Data Engineer", "company": "X", "location": "Berlin",
           "score": 80, "status": "new", "posted_at": "", "description": "x" * 300, "url": "u",
           "ai_summary": "Fit. Similar tools: Snowflake ← PostgreSQL", "notes": ""}
    assert _has_similar(row) and "similar tools: a fit, apply with the tailored CV" in _line(row)
    assert _has_similar({"notes": "Ad keywords: 9 you have · 2 via similar tools (AWS) · 0 missing"})
    assert not _has_similar({"notes": "Ad keywords: 9 you have · 0 via similar tools · 1 missing"})
    assert "make_cv" in SIMILAR_HINT and "comparable to" in SIMILAR_HINT


def test_never_expected_next_to_the_degree():
    from jobhunter.style import drop_expected, tidy
    assert drop_expected("M.Sc. Data Science (expected Dec 2026)") == "M.Sc. Data Science (Dec 2026)"
    assert drop_expected("Apr 2024 – Dec 2026 (expected)") == "Apr 2024 – Dec 2026"
    assert "expected" not in tidy("Master student, expected graduation: March 2027.").lower()
    assert tidy("I am expected to graduate in March 2027.") == "I graduate in March 2027."
    assert drop_expected("Voraussichtlicher Abschluss: März 2027") == "Abschluss: März 2027"
    assert drop_expected("I expected the team to grow.") == "I expected the team to grow."


def test_letter_cleanup_keeps_msc_in_lowercase():
    from jobhunter.humanize import plain
    assert plain("My M.Sc. in Data Science finishes. then I start.") == "My M.Sc. in Data Science finishes. Then I start."


def test_similar_label_is_not_shown_when_a_required_skill_is_missing():
    from jobhunter.multiuser.mcp import _has_similar
    assert not _has_similar({"ai_summary": "You have: SQL · MISSING REQUIRED: SAP BW · Similar tools: X ← Y"})
    assert _has_similar({"ai_summary": "You have: SQL · All required skills: yes · Similar tools: Snowflake ← PostgreSQL"})


def test_a_hedge_word_elsewhere_in_the_sentence_does_not_excuse_a_claim():
    """Independent review, 24 Dec 2026: 'machine learning' and 'translate' let these through."""
    p = profile()
    for text in ("I built machine learning pipelines in Spark on Databricks.", "I translate business needs into Qlik dashboards.",
                 "I adapted our Kafka setup for the team.", "I have used Snowflake for similar projects.",
                 "Instead of manual exports I built pipelines in Databricks.",
                 "I work with PostgreSQL, comparable to Snowflake, and I built Kafka streams."):
        assert check_claims({"letter": text}, p), text
    for text in ("I work with PostgreSQL, comparable to Snowflake and Redshift.", "Ich arbeite mit PostgreSQL, vergleichbar mit Snowflake."):
        assert check_claims({"letter": text}, p) == [], text


PARTS_PROFILE = {"skills": {"BI": ["Power BI", "Tableau"], "Tools": ["Excel"], "Data": ["dbt", "Apache Airflow", "Docker", "PostgreSQL"]}}


@pytest.mark.parametrize("asked,tools", [
    ("DAX", ["Power BI"]), ("Power Query", ["Excel", "Power BI"]), ("DAX or Power Query", ["Excel", "Power BI"]),
    ("DAX and Row-Level Security (RLS)", ["Power BI"]), ("DAX measures", ["Power BI"]), ("Pivot Tables", ["Excel"]),
    ("Airflow DAGs", ["Airflow"]), ("Docker Compose", ["Docker"]), ("Jinja", ["dbt"])])
def test_a_part_of_a_tool_you_use_is_not_missing(asked, tools):
    """Nan, 28 Dec 2026: jobs were skipped for 'missing DAX, Power Query' although he uses Power BI."""
    from jobhunter.similar import part_of_mine
    assert part_of_mine(asked, PARTS_PROFILE) == tools


@pytest.mark.parametrize("asked", ["Advanced DAX", "DAX (very good)", "sehr gute DAX-Kenntnisse", "Strong practical experience with DAX",
                                   "Microsoft Fabric, DAX", "DAX and Power Automate", "Snowflake", "Qlik", "", "DAX-Konzern Erfahrung"])
def test_deep_knowledge_or_another_tool_stays_missing(asked):
    from jobhunter.similar import part_of_mine
    assert part_of_mine(asked, PARTS_PROFILE) == []


def test_without_the_tool_its_part_stays_missing():
    from jobhunter.similar import part_of_mine
    assert part_of_mine("DAX", {"skills": {"BI": ["Tableau"]}}) == []


def test_the_fit_check_opens_a_job_that_only_missed_dax():
    from jobhunter.aicheck import summary, verdict
    ad = {"requirements": [{"skill": "Power BI", "required": True, "candidate_has": True}, {"skill": "DAX", "required": True, "candidate_has": False}],
          "min_years": None, "german_level": "none", "all_required_needed": True}
    search = {"_profile": PARTS_PROFILE, "german_ads_up_to": "B2", "max_years_experience": 2}
    v = verdict(ad, search)
    assert v["skip"] == "" and v["missing"] == [] and v["parts"] == [("DAX", ["Power BI"])]
    assert "Part of a tool you use: DAX (Power BI)" in summary(ad, search)
    ad["requirements"][1]["skill"] = "DAX (very good)"
    assert "missing required DAX (very good)" in verdict(ad, search)["skip"]
    confirmed = {**search, "_profile": {"skills": {"BI": ["Power BI (DAX, Power Query)"]}}}
    assert verdict(ad, confirmed)["skip"] == ""             # you listed it yourself: it counts, also 'very good'
