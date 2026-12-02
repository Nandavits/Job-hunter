import re

from fastapi.testclient import TestClient

from jobhunter import career, fullad
from jobhunter.dashboard import create_app
from jobhunter.models import Job
from jobhunter.storage import Store

AD = "You build dashboards with SQL and Python for our English speaking data team in Berlin. " * 6


class S:
    search = {"skills": {"sql": 3, "python": 2}, "locations": ["berlin"], "title_keywords": ["data analyst"]}
    database_url = ""


def _store(tmp_path):
    return Store(f"sqlite:///{tmp_path / 'j.db'}")


def test_a_copy_from_another_source_gives_the_full_ad(tmp_path):
    store = _store(tmp_path)
    short = Job(source="englishjobs", external_id="1", company="Acme GmbH", title="Data Analyst (m/w/d)",
                url="https://englishjobs.de/clickout/1", location="Berlin", description="Short summary.")
    full = Job(source="greenhouse", external_id="2", company="Acme", title="Data Analyst",
               url="https://boards.greenhouse.io/acme/2", location="Berlin", description=AD)
    store.save([short, full])
    assert fullad.from_copies(store, store.get(short.uid)) == AD


def test_job_agency_match_is_read(monkeypatch):
    from jobhunter.collectors import arbeitsagentur as ba
    hit = Job(source="arbeitsagentur", external_id="10000-1", company="Acme GmbH", title="Data Analyst (m/w/d)",
              url="https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1")
    other = Job(source="arbeitsagentur", external_id="10000-2", company="Other AG", title="Data Analyst", url="u")
    monkeypatch.setattr(career, "agency_search", lambda session, title: [other, hit])
    monkeypatch.setattr(ba, "fetch_detail", lambda session, refnr: {"refnr": refnr})
    monkeypatch.setattr(ba, "parse_detail", lambda data: AD if data["refnr"] == "10000-1" else "")
    assert fullad.from_job_agency(None, {"company": "Acme", "title": "Data Analyst"}) == AD


def test_blocked_ad_is_found_elsewhere_from_the_dashboard(tmp_path):
    store = _store(tmp_path)
    job = Job(source="englishjobs", external_id="3", company="Acme", title="Data Analyst",
              url="https://englishjobs.de/clickout/3", location="Berlin")
    store.save([job])
    c = TestClient(create_app(S(), store, launcher=print, checker=lambda j: None,
                              fetcher=lambda url: "", finder=lambda j: AD))
    c.get(f"/job/{job.uid}")
    assert store.get(job.uid)["description"] == AD


def test_paste_the_ad_yourself(tmp_path):
    store = _store(tmp_path)
    job = Job(source="englishjobs", external_id="4", company="Acme", title="Data Analyst",
              url="https://englishjobs.de/clickout/4", location="Berlin")
    store.save([job])
    c = TestClient(create_app(S(), store, launcher=print, checker=lambda j: None, fetcher=lambda url: ""))
    page = c.get(f"/job/{job.uid}").text
    assert "paste it here" in page
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    assert c.post(f"/job/{job.uid}/ad", data={"text": "too short", "token": token}).status_code == 400
    r = c.post(f"/job/{job.uid}/ad", data={"text": AD, "token": token}, follow_redirects=False)
    assert r.status_code == 303 and store.get(job.uid)["description"].startswith("You build dashboards")
    assert store.get(job.uid)["score"] > 0
    assert "paste it here" not in c.get(f"/job/{job.uid}").text
