import json
from datetime import date, timedelta
from types import SimpleNamespace

from jobhunter.tailor import _safe_rewrites, tailor

PROFILE = {"summary": "ETL pipelines with SQL", "experience": [{"bullets": [
    {"text": "Built dbt models on PostgreSQL powering 190+ Superset charts."},
    {"text": "Developed Airflow DAGs to orchestrate data ingestion and transformation."}]}]}


def test_ad_wording_is_used_but_no_skill_is_added():
    rows = [{"experience": 0, "bullet": 0, "text": "Built dbt models on Snowflake powering 190+ Superset charts."},
            {"experience": 0, "bullet": 1, "text": "Built ETL pipelines with Airflow DAGs for data ingestion and transformation."},
            {"experience": 0, "bullet": 0, "text": "Built dbt models on PostgreSQL powering 250+ Superset charts."}]
    assert _safe_rewrites(rows, PROFILE) == {
        "bullet.0.1": "Built ETL pipelines with Airflow DAGs for data ingestion and transformation."}


def test_tailoring_returns_what_hr_wants_and_uses_ad_wording_on_the_cv(profile, tmp_path):
    from jobhunter.documents import make_documents
    import re, zipfile
    original = profile["experience"][0]["bullets"][1]["text"]
    payload = {
        "title": "Data Engineer", "summary": "Data engineer with SQL and dbt.",
        "bullet_order": [{"experience": 0, "order": [1, 0]}], "skills_order": [],
        "cover_letter": ["a " * 60, "b " * 60, "c " * 60, "d " * 60], "fit_notes": [], "gaps": [],
        "bullet_rewrites": [{"experience": 0, "bullet": 1, "text": original.replace("Build and maintain", "Develop")}],
        "requirements": [{"requirement": "SQL", "must_have": True, "you_have": "yes", "evidence": "daily SQL"},
                         {"requirement": "Snowflake", "must_have": True, "you_have": "no", "evidence": "not in profile"}],
        "interview_tips": ["Explain how dbt on PostgreSQL carries over to Snowflake."],
    }
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="1", input=payload)])))
    job = {"company": "Acme", "title": "Data Engineer", "location": "Berlin", "description": "SQL, dbt, Snowflake. " * 20}
    t = tailor(profile, job, client=client)
    assert t.bullet_order[0][:2] == [1, 0]                        # the list form works (also with Gemini)
    assert [r["you_have"] for r in t.requirements] == ["yes", "no"] and t.interview_tips
    docs = make_documents(profile, t, job, tmp_path, make_pdf=False)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(docs["cv_docx"]).read("word/document.xml").decode())
    assert original.replace("Build and maintain", "Develop") in text and original not in text


def test_fresh_jobs_and_apply_now_email(settings, tmp_path, monkeypatch):
    from jobhunter import notify, pipeline
    assert pipeline.is_fresh({"posted_at": date.today().isoformat()})
    assert not pipeline.is_fresh({"posted_at": (date.today() - timedelta(days=5)).isoformat()})
    assert pipeline.is_fresh({"posted_at": ""})
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda *a: sent.append(a) or True)
    monkeypatch.setenv("GMAIL_ADDRESS", "me@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    folder = tmp_path / "job"
    folder.mkdir()
    (folder / "tailoring.json").write_text(json.dumps({"what_hr_wants": [
        {"requirement": "SQL", "must_have": True, "you_have": "yes"},
        {"requirement": "Snowflake", "must_have": True, "you_have": "no"}]}))
    (folder / "cv.pdf").write_text("x")
    jobs = {"a": {"uid": "a", "title": "Data Engineer", "company": "Acme", "score": 85, "location": "Berlin",
                  "posted_at": date.today().isoformat(), "url": "https://acme.example/jobs/1"},
            "b": {"uid": "b", "title": "Analyst", "company": "Low", "score": 50, "posted_at": "", "url": "https://x"}}
    store = SimpleNamespace(get=lambda uid: jobs.get(uid))
    assert pipeline.send_apply_now(settings, store, {"a": {"folder": str(folder), "cv_pdf": str(folder / "cv.pdf")},
                                                     "b": {"folder": str(folder)}})
    [(_, _, subject, body, _, files)] = sent
    assert subject == "Job Hunter: APPLY NOW – Data Engineer at Acme"
    assert "must-haves you have: 1/2" in body and "Missing: Snowflake" in body and "https://acme.example/jobs/1" in body
    assert files == [str(folder / "cv.pdf")]
