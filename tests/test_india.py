import re
import zipfile
from pathlib import Path

import pytest
import yaml

from jobhunter import region
from jobhunter.collectors.email_alerts import board_for_sender, indeed_url, parse_board_html
from jobhunter.config import load_settings
from jobhunter.documents import make_documents
from jobhunter.filters import evaluate
from jobhunter.models import Job
from jobhunter.tailor import tailor

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def india():
    return load_settings(yaml.safe_load((FIX / "config_india.yaml").read_text(encoding="utf-8")),
                         yaml.safe_load((FIX / "profile_india_student.yaml").read_text(encoding="utf-8")))


AD = "Python machine learning PyTorch SQL internship for students in our AI team. " * 5


@pytest.mark.parametrize("title,where,keep", [
    ("Machine Learning Intern", "Bengaluru, Karnataka", True),
    ("AI/ML Internship (6 months)", "Remote", True),
    ("Data Science Intern", "Pune, MH, IN", True),
    ("Summer Intern - Software Development", "Hyderabad, Telangana", True),
    ("Software Engineer", "Bengaluru", False),              # not an internship
    ("Machine Learning Intern", "London, UK", False),       # not in India
    ("Machine Learning Intern", "Remote - US", False),
    ("Sales Intern", "Mumbai", False),                      # not tech
    ("Machine Learning Intern", "Remote in Berlin", False),
])
def test_only_tech_internships_in_india(india, title, where, keep):
    job = Job(source="t", external_id=title + where, company="Acme", title=title, url="https://x",
              location=where, description=AD)
    evaluate(job, india.search)
    assert (not job.excluded_reason) == keep, job.excluded_reason


def test_germany_is_unchanged(settings_factory=None):
    job = Job(source="t", external_id="1", company="Acme", title="Machine Learning Intern", url="https://x",
              location="Bengaluru", description=AD)
    assert region.region({}) == "germany"
    assert region.board_for_region({"ats": "workday", "slug": "a/b"}, "germany") == {"ats": "workday", "slug": "a/b"}
    assert job.location == "Bengaluru"


def test_company_boards_are_filtered_to_india():
    b = region.board_for_region({"name": "Bosch", "ats": "smartrecruiters", "slug": "BoschGroup"}, "india")
    assert b["country_code"] == "in" and b["country"] == "IN" and b["country_name"] == "India"
    assert re.search(b["country_pattern"], "Bangalore", re.I)


def test_indian_job_sites_in_alert_emails():
    assert board_for_sender("Naukri <naukrialerts@naukri.com>") == "naukri"
    assert board_for_sender("Internshala <noreply@internshala.com>") == "internshala"
    assert board_for_sender("foundit <alerts@foundit.in>") == "foundit"
    assert board_for_sender("Unstop <noreply@unstop.com>") == "unstop"
    assert indeed_url("https://in.indeed.com/rc/clk?jk=ab12", "ab12") == "https://in.indeed.com/viewjob?jk=ab12"
    html = ('<table><tr><td><a href="https://internshala.com/internship/detail/ml-internship-at-acme123">'
            'Machine Learning Internship</a><br>Acme AI Labs<br>Bangalore</td></tr>'
            '<tr><td><a href="https://internshala.com/unsubscribe">Unsubscribe</a></td></tr></table>')
    jobs = parse_board_html(html, "internshala")
    assert [(j.title, j.company, j.location) for j in jobs] == [("Machine Learning Internship", "Acme AI Labs", "Bangalore")]


def test_student_cv_starts_with_education_and_shows_marks(india, tmp_path):
    p = india.profile
    job = {"company": "Acme AI", "title": "Machine Learning Intern", "location": "Bengaluru", "description": AD}
    t = tailor(p, job)
    assert t.letter_paragraphs[0].startswith("I am applying for the Machine Learning Intern at Acme AI")
    docs = make_documents(p, t, job, tmp_path, make_pdf=False)
    text = re.sub(r"<[^>]+>", " ", zipfile.ZipFile(docs["cv_docx"]).read("word/document.xml").decode())
    order = [h for h in ("SUMMARY", "EDUCATION", "TECHNICAL SKILLS", "PROJECTS", "ACHIEVEMENTS") if h in text]
    assert sorted(order, key=text.index) == ["SUMMARY", "EDUCATION", "TECHNICAL SKILLS", "PROJECTS", "ACHIEVEMENTS"]
    assert "CGPA 8.4/10" in text and "92%" in text and "PROFESSIONAL EXPERIENCE" not in text


def test_student_profile_passes_the_settings_check():
    from jobhunter.checksettings import check_text
    ok, _ = check_text((FIX / "profile_india_student.yaml").read_text(encoding="utf-8"))
    assert ok


def test_indian_company_websites_are_guessed_with_indian_domains(monkeypatch):
    from jobhunter import career
    assert career.company_websites("Zoho", career.INDIA_TLDS) == [
        "https://www.zoho.com", "https://www.zoho.in", "https://www.zoho.co.in"]
    called = []
    monkeypatch.setattr(career, "from_known_boards", lambda s, c, t: ("", ""))
    monkeypatch.setattr(career, "from_job_agency", lambda s, c, t: called.append("agency") or ("", ""))
    monkeypatch.setattr(career, "find_on_company_boards", lambda s, c, t: ("", ""))
    monkeypatch.setattr(career, "from_company_website",
                        lambda s, c, t, tlds=career.SITE_TLDS: called.append(tlds) or ("", ""))
    career.find_career_link(None, {"company": "Zoho", "title": "ML Intern", "location": "Chennai",
                                   "url": "https://internshala.com/x"})
    assert called == [career.INDIA_TLDS]                     # no German job agency for an Indian job


@pytest.mark.parametrize("url", ["https://www.naukri.com/job-listings-x", "https://internshala.com/internship/detail/x",
                                 "https://www.foundit.in/job/x", "https://unstop.com/x", "https://cutshort.io/job/x",
                                 "https://www.instahyre.com/job-1", "https://www.hirist.tech/j/x"])
def test_indian_job_sites_are_not_company_pages(url):
    from jobhunter.career import good_link
    assert not good_link(url)


def test_only_internship_pages_are_opened_on_workday():
    from jobhunter.collectors import ats

    class R:
        def __init__(self, data, code=200): self.data, self.status_code = data, code
        def json(self): return self.data

    opened = []

    class S:
        def post(self, url, json=None, timeout=None):
            if json.get("limit") == 1:
                return R({"facets": []})
            return R({"jobPostings": [] if json["offset"] else [
                {"title": "Machine Learning Intern", "externalPath": "/job/Bangalore/ML-Intern_1", "locationsText": "Bangalore, India"},
                {"title": "Senior Architect", "externalPath": "/job/Bangalore/Architect_2", "locationsText": "Bangalore, India"}]})

    def fake_get(session, url, **kw):
        opened.append(url)
        return R({"jobPostingInfo": {"jobDescription": "<p>Python</p>"}})

    ats.WORKDAY_PAUSE = 0
    import jobhunter.collectors.ats as mod
    orig, mod.get = mod.get, fake_get
    try:
        board = region.board_for_region({"name": "X", "ats": "workday", "host": "x.wd1.myworkdayjobs.com",
                                         "tenant": "x", "site": "Ext", "queries": ["intern"]}, "india", True)
        jobs = ats.fetch_workday(S(), board)
    finally:
        mod.get = orig
    assert [j.title for j in jobs] == ["Machine Learning Intern"] and len(opened) == 1
