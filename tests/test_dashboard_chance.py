import json
from datetime import date

from fastapi.testclient import TestClient

from jobhunter.dashboard import create_app
from jobhunter.models import Job
from jobhunter.storage import Store


def test_list_and_job_page_show_interview_chance_and_what_hr_wants(settings, tmp_path, monkeypatch):
    from jobhunter import dashboard
    monkeypatch.setattr(dashboard, "OUTPUT_DIR", tmp_path / "output")
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    junior = Job("t", "1", "Acme", "Junior Data Analyst", "https://x/1", posted_at=date.today().isoformat(),
                 description="SQL and Python. " * 20)
    senior = Job("t", "2", "Beta", "Senior Data Engineer", "https://x/2", posted_at=date.today().isoformat(),
                 description="At least 6 years of experience in data engineering. SQL. " * 5)
    junior.score, senior.score = 70, 90
    store.save([junior, senior])
    folder = tmp_path / "output" / "job"
    folder.mkdir(parents=True)
    (folder / "cv.pdf").write_text("x")
    (folder / "tailoring.json").write_text(json.dumps({
        "what_hr_wants": [{"requirement": "SQL", "must_have": True, "you_have": "yes", "evidence": "daily SQL"}],
        "interview_tips": ["Mention your dbt work."], "bullets_in_ad_wording": 3}))
    store.update(junior.uid, status="prepared", cv_path=str(folder / "cv.pdf"))
    client = TestClient(create_app(store=store, settings=settings, fetcher=lambda u: ""))
    page = client.get("/?age=all").text
    assert "Interview chance" in page
    assert page.index("Junior Data Analyst") < page.index("Senior Data Engineer")   # chance beats raw score
    job = client.get(f"/job/{junior.uid}").text
    assert "Interview chance" in job and "What HR wants" in job and "Mention your dbt work." in job
    assert "3 CV bullet points use the ad" in job
