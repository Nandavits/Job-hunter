import json

from jobhunter import aicheck
from jobhunter.models import Job
from jobhunter.pipeline import rescore_open_jobs
from jobhunter.storage import Store

SEARCH = {"skills": {"sql": 3, "python": 2}, "locations": ["berlin"], "title_keywords": ["data analyst"]}


def test_ai_score_is_not_overwritten_by_the_keyword_score(tmp_path, monkeypatch):
    monkeypatch.setattr(aicheck, "FOLDER", tmp_path / "ai-checks")
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    job = Job(source="arbeitnow", external_id="1", company="Acme", title="Data Analyst", url="https://x/1",
              location="Berlin", description="SQL and Python every day. English speaking team. " * 4)
    store.save([job])
    rescore_open_jobs(store, SEARCH)
    keyword_score = store.get(job.uid)["score"]
    assert keyword_score > 20 and store.get(job.uid)["status"] == "new"
    store.update(job.uid, score=keyword_score - 15)            # the AI read the ad and scored it lower
    (tmp_path / "ai-checks").mkdir()
    (tmp_path / "ai-checks" / f"{job.uid}.json").write_text(json.dumps({"key": "x"}))
    for _ in range(3):                                        # every run used to put the keyword score back
        rescore_open_jobs(store, SEARCH)
    assert store.get(job.uid)["score"] == keyword_score - 15


def test_jobs_without_an_ai_check_still_get_the_keyword_score(tmp_path, monkeypatch):
    monkeypatch.setattr(aicheck, "FOLDER", tmp_path / "ai-checks")
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    job = Job(source="arbeitnow", external_id="2", company="Acme", title="Data Analyst", url="https://x/2",
              location="Berlin", description="SQL and Python every day. English speaking team. " * 4)
    store.save([job])
    store.update(job.uid, score=1)
    rescore_open_jobs(store, SEARCH)
    assert store.get(job.uid)["score"] > 1
