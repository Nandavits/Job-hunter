import json

import pytest

from jobhunter import rag
from jobhunter.models import Job
from jobhunter.storage import Store


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    from jobhunter import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(rag, "_backend", "tfidf")
    monkeypatch.setattr(rag, "_embedder", None)


def _applied(store, tmp_path, title, company, ad, status, letter):
    job = Job("test", title + company, company, title, "https://x", location="Berlin", description=ad)
    store.save([job])
    folder = tmp_path / "out" / company
    folder.mkdir(parents=True)
    (folder / "tailoring.json").write_text(json.dumps({"summary": f"summary for {company}", "letter": [letter]}))
    (folder / "cv.pdf").write_text("x")
    store.update(job.uid, status=status, cv_path=str(folder / "cv.pdf"))
    return job


def test_similar_past_applications_with_outcome_go_into_the_prompt(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    _applied(store, tmp_path, "Data Engineer", "Alpha", "dbt Airflow Snowflake ETL pipelines data warehouse SQL Python",
             "interview", "I built ETL pipelines with dbt and Airflow.")
    _applied(store, tmp_path, "Data Engineer", "Beta", "ETL pipelines dbt Airflow SQL Python data platform",
             "rejected", "I am a motivated team player.")
    _applied(store, tmp_path, "Nurse", "Clinic", "patient care hospital shifts nursing", "rejected", "care")
    assert rag.sync_applications(store) == 3
    assert rag.sync_applications(store) == 0                       # nothing changed: nothing embedded again
    new = {"uid": "n1", "title": "Data Engineer", "company": "Gamma",
           "description": "We need ETL pipelines with dbt, Airflow and Snowflake. SQL and Python."}
    past = rag.similar_applications(new)
    assert [p["company"] for p in past] == ["Alpha", "Beta"]        # interview first; the nurse job not similar
    block = rag.examples_for_prompt(new)
    assert "Data Engineer at Alpha -> outcome: INTERVIEW" in block and "every fact must still come from" in block


def test_outcome_change_is_picked_up_without_new_embedding(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    job = _applied(store, tmp_path, "Data Analyst", "Delta", "SQL Power BI dashboards reporting", "applied", "x")
    rag.sync_applications(store)
    store.update(job.uid, status="interview")
    assert rag.sync_applications(store) == 0
    assert rag.similar_applications({"uid": "z", "title": "Data Analyst", "description": "SQL Power BI dashboards"})[0][
        "outcome"] == "interview"


def test_form_answer_found_for_reworded_question_but_never_across_kinds(tmp_path):
    from jobhunter import formfill_ai
    formfill_ai.save_answer("Why do you want to work for our company?", "Because ...")
    formfill_ai.save_answer("What are your salary expectations?", "55,000 EUR")
    assert formfill_ai.remembered("Why do you want to work for our company") == "Because ..."     # exact
    assert formfill_ai.remembered("Why do you want to work at our company?") == "Because ..."     # reworded
    assert formfill_ai.remembered("What is your expected start date?") == ""                      # other kind
    assert formfill_ai.remembered("Tell us about a hobby") == ""
