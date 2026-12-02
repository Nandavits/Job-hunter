import pytest

from jobhunter import posts
from jobhunter.filters import evaluate

RECRUITER = {
    "urn": "urn:li:activity:7400000000000000001", "author": "Anna Schmidt",
    "headline": "Senior Talent Acquisition Partner at Zalando | Tech Hiring",
    "author_url": "https://www.linkedin.com/in/anna-schmidt-123?miniProfileUrn=x",
    "text": "We're hiring! 🚀 Our Payments team in Berlin is looking for a Senior Data Analyst (m/w/d) and a "
            "Data Engineer. SQL, Python, dbt. Apply here: https://jobs.zalando.com/de/jobs/12345 …see more",
    "links": ["https://www.linkedin.com/in/anna-schmidt-123", "https://jobs.zalando.com/de/jobs/12345"],
}
COMPANY_PAGE = {
    "urn": "urn:li:activity:7400000000000000002", "author": "Acme Analytics GmbH", "headline": "Software · 200 followers",
    "author_url": "https://www.linkedin.com/company/acme-analytics/",
    "text": "#hiring Werkstudent Data Analytics (m/w/d) in München. Bewirb dich jetzt!",
    "links": ["https://acme-analytics.jobs.personio.de/job/998"],
}
FEE = {
    "urn": "urn:li:activity:7400000000000000003", "author": "Job Updates", "headline": "Helping you get hired",
    "author_url": "https://www.linkedin.com/in/jobupdates", "links": [],
    "text": "Urgent hiring Data Analyst, work from home, no interview! Pay a small registration fee of 50 EUR. "
            "Contact on WhatsApp +49 151 000000",
}
BAIT = {
    "urn": "urn:li:activity:7400000000000000004", "author": "Career Guru", "headline": "Career coach",
    "author_url": "https://www.linkedin.com/in/guru", "links": [],
    "text": "Hiring Data Analyst in Germany! Comment 'interested' and drop your CV in the comments. Mail hr.jobs@gmail.com",
}
NOT_HIRING = {"urn": "urn:li:activity:7400000000000000005", "author": "X", "headline": "Data Analyst at Foo",
              "author_url": "https://www.linkedin.com/in/x", "links": [],
              "text": "5 SQL tricks every data analyst should know"}


def test_recruiter_post_gives_genuine_jobs():
    jobs = posts.parse(RECRUITER, ["data analyst", "data engineer"])
    assert [j["title"] for j in jobs] == ["Senior Data Analyst (m/w/d)", "Data Engineer"]
    j = jobs[0]
    assert j["company"] == "Zalando" and j["location"] == "Berlin, Germany"
    assert j["apply_url"] == "https://jobs.zalando.com/de/jobs/12345"
    assert j["verdict"] == "looks genuine"
    assert any("works at Zalando" in r for r in j["reasons"])
    assert j["poster_url"] == "https://www.linkedin.com/in/anna-schmidt-123"
    assert j["post_url"] == "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000001/"


def test_company_page_post():
    [j] = posts.parse(COMPANY_PAGE, ["data analyst"])
    assert j["title"] == "Werkstudent Data Analytics (m/w/d)" and j["company"] == "Acme Analytics GmbH"
    assert j["location"].startswith("München") and j["verdict"] == "looks genuine"


@pytest.mark.parametrize("post,verdict", [(FEE, "likely fake"), (BAIT, "check carefully")])
def test_suspicious_posts(post, verdict):
    [j] = posts.parse(post, ["data analyst"])
    assert j["verdict"] == verdict, j["reasons"]


def test_not_a_hiring_post():
    assert posts.parse(NOT_HIRING, ["data analyst"]) == []


def test_fake_posts_are_never_saved_and_others_become_normal_jobs(tmp_path, monkeypatch, settings):
    monkeypatch.setattr(posts, "DATA_DIR", tmp_path)
    counts = posts.save([RECRUITER, COMPANY_PAGE, FEE, BAIT, NOT_HIRING], ["data analyst", "data engineer"])
    assert counts == {"posts": 5, "jobs": 4, "fake": 1, "new": 4}
    jobs = posts.recent_jobs()
    assert {j.title for j in jobs} == {"Senior Data Analyst (m/w/d)", "Data Engineer",
                                       "Werkstudent Data Analytics (m/w/d)", "Data Analyst"}
    job = next(j for j in jobs if j.company == "Zalando" and "Senior" in j.title)
    assert job.source == "linkedin-post" and job.url == "https://jobs.zalando.com/de/jobs/12345"
    assert posts.info(job.uid)["verdict"] == "looks genuine"
    evaluate(job, settings.search)                     # goes through the normal filters like every job
    assert job.score >= 0
    # seen again later: still one job, not a duplicate
    assert posts.save([RECRUITER], ["data analyst", "data engineer"])["new"] == 0


def test_job_page_shows_post_and_poster(tmp_path, monkeypatch, settings):
    from fastapi.testclient import TestClient
    from jobhunter.dashboard import create_app
    from jobhunter.storage import Store
    monkeypatch.setattr(posts, "DATA_DIR", tmp_path)
    posts.save([RECRUITER], ["data analyst"])
    job = posts.recent_jobs()[0]
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    store.save([job])
    client = TestClient(create_app(store=store, settings=settings, fetcher=lambda u: ""))
    html = client.get(f"/job/{job.uid}").text
    assert "From a LinkedIn hiring post" in html and "Looks genuine" in html
    assert "https://www.linkedin.com/in/anna-schmidt-123" in html and "never follows" in html


def test_every_title_is_searched_in_turn(tmp_path, monkeypatch):
    from jobhunter import social
    monkeypatch.setattr(social, "DATA_DIR", tmp_path)
    titles = ["data analyst", "data engineer", "bi developer", "analytics engineer", "data scientist"]
    runs = [social.hiring_pages(titles, "germany", 3) for _ in range(2)]
    searched = [u.split("keywords=hiring%20")[1].split("%20germany")[0].replace("%20", " ") for r in runs for u in r]
    assert searched == ["data analyst", "data engineer", "bi developer", "analytics engineer", "data scientist",
                        "data analyst"]


def test_sign_in_opens_a_normal_browser_not_a_remote_controlled_one(tmp_path, monkeypatch):
    import subprocess
    from jobhunter import social
    monkeypatch.setattr(social, "DATA_DIR", tmp_path)
    monkeypatch.setattr(social, "_browser_exe", lambda d: "C:/Edge/msedge.exe")
    started = []

    class P:
        def __init__(self, args): started.append(args)
        def wait(self): return 0
    monkeypatch.setattr(subprocess, "Popen", P)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    report = social.run({}, login=True)
    [args] = started
    assert args[0] == "C:/Edge/msedge.exe" and args[1] == f"--user-data-dir={(tmp_path / 'browser-profile').resolve()}"
    assert "linkedin.com/login" in args[-1] and not any("remote-debugging" in a for a in args)
    assert report["pages"] == 0


def test_sign_in_uses_the_browser_the_reader_uses(tmp_path, monkeypatch):
    from jobhunter import social
    monkeypatch.setattr(social, "DATA_DIR", tmp_path)
    for var, base in (("PROGRAMFILES", tmp_path / "pf"), ("PROGRAMFILES(X86)", tmp_path / "pf86"),
                      ("LOCALAPPDATA", tmp_path / "la")):
        monkeypatch.setenv(var, str(base))
    chrome = tmp_path / "pf" / "Google/Chrome/Application/chrome.exe"
    edge = tmp_path / "pf86" / "Microsoft/Edge/Application/msedge.exe"
    for exe in (chrome, edge):
        exe.parent.mkdir(parents=True)
        exe.write_text("")
    profile = tmp_path / "browser-profile"
    (profile / "Default" / "EdgeWallet").mkdir(parents=True)      # Edge was used once: does not matter
    assert social._browser_exe(profile) == str(chrome)            # the reader opens Chrome first
    (tmp_path / "browser-channel.txt").write_text("msedge")
    assert social._browser_exe(profile) == str(edge)
