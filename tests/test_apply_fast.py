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


def test_interview_chance_prefers_fresh_entry_level_jobs_you_qualify_for():
    from jobhunter.filters import interview_chance
    cfg = {"max_years_experience": 2}
    today = date.today().isoformat()
    junior, why = interview_chance({"title": "Junior Data Engineer (m/w/d)", "score": 70, "posted_at": today,
                                    "description": "At least 1 year of experience with SQL."}, cfg)
    senior, why_s = interview_chance({"title": "Senior Data Engineer", "score": 85, "posted_at": today,
                                      "description": "At least 5 years of experience in data engineering."}, cfg)
    old, why_o = interview_chance({"title": "Data Analyst", "score": 85, "description": "",
                                   "posted_at": (date.today() - timedelta(days=20)).isoformat()}, cfg)
    assert junior > old > senior
    assert "entry level fits you" in why and any("5+ years" in w for w in why_s) and any("20 days" in w for w in why_o)


def test_morning_list_once_a_day_best_chance_first(settings, tmp_path, monkeypatch):
    from datetime import datetime
    from jobhunter import notify, pipeline
    from jobhunter.models import Job
    from jobhunter.storage import Store
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda *a: sent.append(a) or True)
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    today = date.today().isoformat()
    for title, score in (("Senior Data Engineer", 85), ("Junior Data Engineer", 75)):
        job = Job("t", title, "Acme", title, "https://x/" + title.split()[0], posted_at=today,
                  description="SQL and Python. " * 10)
        job.score = score
        store.save([job])
        store.update(job.uid, status="prepared")
    early = datetime.combine(date.today(), datetime.min.time()).replace(hour=5)
    assert not pipeline.send_morning_list(settings, store, now=early)            # before 7: nothing
    seven = early.replace(hour=7, minute=5)
    assert pipeline.send_morning_list(settings, store, now=seven)
    assert not pipeline.send_morning_list(settings, store, now=seven.replace(minute=35))   # once a day
    body = sent[0][3]
    assert body.index("Junior Data Engineer") < body.index("Senior Data Engineer") if "Senior" in body else True


def test_ranking_learns_from_your_outcomes(tmp_path, monkeypatch):
    import json as _json
    from jobhunter import config, filters
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    (tmp_path / "rag").mkdir()
    items = ([{"meta": {"title": "Data Analyst", "outcome": o}} for o in ["interview"] * 3 + ["applied"] * 9]
             + [{"meta": {"title": "Data Engineer", "outcome": o}} for o in ["rejected"] * 6 + ["applied"] * 12])
    (tmp_path / "rag" / "applications.json").write_text(_json.dumps({"items": items}))
    up, why_up = filters.learned_adjustment("Junior Data Analyst (m/w/d)")
    down, why_down = filters.learned_adjustment("Data Engineer")
    assert up > 0 and "3 interview calls out of 12" in why_up
    assert down < 0 and "0 interview calls out of 18" in why_down
    assert filters.learned_adjustment("Nurse") == (0, "")


def test_workday_skips_unwanted_roles_before_opening_pages(monkeypatch):
    import jobhunter.collectors.ats as mod
    from jobhunter.filters import title_matches

    class R:
        def __init__(self, data): self.data, self.status_code = data, 200
        def json(self): return self.data

    class S:
        def post(self, url, json=None, timeout=None):
            if json.get("limit") == 1:
                return R({"facets": []})
            return R({"jobPostings": [] if json["offset"] else [
                {"title": "Data Analyst", "externalPath": "/job/Berlin/DA_1", "locationsText": "Berlin, Germany"},
                {"title": "Sr Manager, Facilities", "externalPath": "/job/Berlin/SM_2", "locationsText": "Berlin, Germany"},
                {"title": "Nurse", "externalPath": "/job/Berlin/N_3", "locationsText": "2 Locations"}]})
    opened = []
    monkeypatch.setattr(mod, "WORKDAY_PAUSE", 0)
    monkeypatch.setattr(mod, "get", lambda s, url, **kw: opened.append(url) or R({"jobPostingInfo": {}}))
    search = {"title_keywords": ["data analyst", "data engineer"], "exclude_title_keywords": ["manager"]}
    jobs = mod.fetch_workday(S(), {"name": "X", "host": "x.wd1.myworkdayjobs.com", "tenant": "x", "site": "Ext",
                                   "queries": ["data"], "_title_ok": lambda j: not title_matches(j, search)})
    assert [j.title for j in jobs] == ["Data Analyst"] and len(opened) == 1


def test_workday_job_page_address_when_site_name_is_in_the_host(monkeypatch):
    import jobhunter.collectors.ats as mod

    class R:
        def __init__(self, data): self.data, self.status_code = data, 200
        def json(self): return self.data

    class S:
        def post(self, url, json=None, timeout=None):
            if json.get("limit") == 1:
                return R({"facets": []})
            return R({"jobPostings": [] if json["offset"] else [
                {"title": "Data Analyst", "externalPath": "/job/Berlin/DA_1", "locationsText": "Berlin, Germany"}]})
    opened = []
    monkeypatch.setattr(mod, "WORKDAY_PAUSE", 0)
    monkeypatch.setattr(mod, "get", lambda s, url, **kw: opened.append(url) or R({"jobPostingInfo": {}}))
    mod.fetch_workday(S(), {"name": "flaschenpost", "host": "flaschenpost.wd103.myworkdayjobs.com",
                            "tenant": "flaschenpost", "site": "flaschenpost", "queries": ["data"]})
    assert opened == ["https://flaschenpost.wd103.myworkdayjobs.com/wday/cxs/flaschenpost/flaschenpost/job/Berlin/DA_1"]
