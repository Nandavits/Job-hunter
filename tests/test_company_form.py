from jobhunter import career
from jobhunter.models import Job

AD = "We are looking for a Data Analyst with SQL and Python. " * 6


def test_only_the_employers_own_job_page_counts():
    assert career.good_link("https://boards.greenhouse.io/acme/jobs/123")
    assert career.good_link("https://acme.jobs.personio.de/job/55")
    for bad in ["", "https://www.stepstone.de/stellenangebote--x-123-inline.html", "https://www.linkedin.com/jobs/view/1",
                "https://www.acme.de/", "https://www.acme.de/karriere", "https://englishjobs.de/clickout/9",
                "https://www.arbeitsagentur.de/jobsuche/jobdetail/1", "mailto:jobs@acme.de"]:
        assert not career.good_link(bad), bad


def test_known_board_needs_the_same_company_and_title(monkeypatch):
    import jobhunter.discovery as disc
    monkeypatch.setattr(disc, "companies", lambda path=None: {
        "greenhouse:datasol": {"ats": "greenhouse", "slug": "datasol", "name": "Data Solutions AG"},
        "greenhouse:acme": {"ats": "greenhouse", "slug": "acme", "name": "Acme"}})
    boards = {"datasol": [Job(source="greenhouse", external_id="1", company="Data Solutions AG", title="Data Analyst",
                              url="https://boards.greenhouse.io/datasol/jobs/1")],
              "acme": [Job(source="greenhouse", external_id="2", company="Acme", title="Backend Engineer",
                           url="https://boards.greenhouse.io/acme/jobs/2"),
                       Job(source="greenhouse", external_id="3", company="Acme", title="Data Analyst (m/w/d)",
                           url="https://boards.greenhouse.io/acme/jobs/3", description=AD)]}
    monkeypatch.setattr(career.ats, "fetch_company", lambda session, c: boards[c["slug"]])
    link, text = career.from_known_boards(None, "Data Analytics GmbH", "Data Analyst")
    assert link == "" and text == ""                    # "Data Analytics" is not "Data Solutions"
    link, text = career.from_known_boards(None, "Acme GmbH", "Data Analyst")
    assert link == "https://boards.greenhouse.io/acme/jobs/3" and text == AD


def test_job_agency_gives_the_employer_link(monkeypatch):
    from jobhunter.collectors import arbeitsagentur as ba
    hits = [Job(source="arbeitsagentur", external_id="1", company="Other GmbH", title="Data Analyst", url="u",
                apply_url="https://other.jobs.personio.de/job/1"),
            Job(source="arbeitsagentur", external_id="2", company="Acme GmbH", title="Data Analyst (m/w/d)", url="u",
                apply_url="https://acme.jobs.personio.de/job/2")]
    monkeypatch.setattr(career, "agency_search", lambda session, title: hits)
    monkeypatch.setattr(ba, "fetch_detail", lambda session, refnr: {})
    monkeypatch.setattr(ba, "parse_detail", lambda data: AD)
    assert career.from_job_agency(None, "Acme", "Data Analyst") == ("https://acme.jobs.personio.de/job/2", AD)


def test_lookups_in_order_and_badges_are_never_matched(monkeypatch):
    calls = []

    def nothing(name):
        def f(session, company, title):
            calls.append(name)
            return "", ""
        f.__name__ = name
        return f
    monkeypatch.setattr(career, "from_known_boards", nothing("known"))
    monkeypatch.setattr(career, "from_job_agency", lambda s, c, t: ("https://acme.jobs.personio.de/job/7", AD))
    monkeypatch.setattr(career, "find_on_company_boards", nothing("guess"))
    job = {"url": "https://www.stepstone.de/stellenangebote--x-1-inline.html", "company": "Acme", "title": "Data Analyst"}
    assert career.find_career_link(None, job)[0] == "https://acme.jobs.personio.de/job/7"
    assert calls == ["known"]                           # stopped at the first good link
    assert career.find_career_link(None, {**job, "company": "Easy Apply"}) == ("", "")


def test_job_agency_link_from_the_detail_page(monkeypatch):
    from jobhunter.collectors import arbeitsagentur as ba
    hit = Job(source="arbeitsagentur", external_id="9", company="Acme GmbH", title="Data Analyst", url="u")
    monkeypatch.setattr(career, "agency_search", lambda session, title: [hit])
    monkeypatch.setattr(ba, "fetch_detail", lambda session, refnr: {"externeUrl": "https://acme.jobs.personio.de/job/9"})
    monkeypatch.setattr(ba, "parse_detail", lambda data: AD)
    assert career.from_job_agency(None, "Acme", "Data Analyst")[0] == "https://acme.jobs.personio.de/job/9"


def test_city_added_by_indeed_is_removed():
    assert career.clean_company("Allianz - Frankfurt am Main") == "Allianz"
    assert career.clean_company("ENERCON GmbH - Magdeburg") == "ENERCON GmbH"
    assert career.clean_company("Simon Hegele Gesellschaft") == "Simon Hegele Gesellschaft"


def test_workday_and_successfactors_on_company_addresses_open_in_chrome():
    from jobhunter.autofill import manual_only
    assert manual_only("https://jobs.uniper.energy/job/Duesseldorf-Working-Student-40221/1459721633/?feedId=null&utm_source=J2WRSS")
    assert manual_only("https://career.enercon.de/job/Aurich-AI-Engineer-NI-26605/1355680555/")
    assert manual_only("https://flaschenpost.wd103.myworkdayjobs.com/flaschenpost/job/Office/Data_JR1314")
    assert not manual_only("https://heydata.teamtailor.com/jobs/8806823-ai-engineer-all-genders")
    assert not manual_only("https://jobs.ashbyhq.com/liqid-lig/d8bca956/application")


def test_job_agency_is_left_alone_after_a_refusal(monkeypatch):
    from jobhunter.collectors import arbeitsagentur as ba
    calls = []
    monkeypatch.setattr(career, "_agency", {"used": 0, "blocked": False, "cache": {}})
    monkeypatch.setattr(ba, "get", lambda *a, **k: calls.append(1))      # None = refused
    assert career.agency_search(None, "Data Analyst") is None
    assert career.agency_search(None, "Data Engineer") is None
    assert len(calls) == 1


def test_stepstone_alert_header_is_not_a_job():
    from jobhunter.collectors.email_alerts import real_job
    assert not real_job(Job(source="email", external_id="1", company="Good Fit",
                            title="We found these new jobs that match your search", url="u"))
    assert not real_job(Job(source="email", external_id="2", company="Strong Fit", title="Data Analyst", url="u"))
    assert real_job(Job(source="email", external_id="3", company="Acme", title="Data Analyst (m/w/d)", url="u"))


class _Resp:
    def __init__(self, text, url):
        self.text, self.url, self.status_code = text, url, 200


def test_company_website_leads_to_its_job_system(monkeypatch):
    pages = {"https://www.acmerobotics.de/karriere":
             '<html>Acme Robotics GmbH Karriere <a href="https://acme-robotics.jobs.personio.de/">Jobs</a></html>'}
    monkeypatch.setattr(career, "get", lambda session, url, **k: _Resp(pages[url], url) if url in pages else None)
    jobs = [Job(source="personio", external_id="1", company="Acme Robotics", title="Data Analyst (m/w/d)",
                url="https://acme-robotics.jobs.personio.de/job/1", description=AD)]
    seen = []
    monkeypatch.setattr(career.ats, "fetch_company", lambda session, c: seen.append(c) or jobs)
    monkeypatch.setattr("jobhunter.discovery.learn", lambda items, **k: 0)
    link, text = career.from_company_website(None, "Acme Robotics GmbH", "Data Analyst")
    assert link == "https://acme-robotics.jobs.personio.de/job/1" and text == AD
    assert seen[0]["ats"] == "personio" and seen[0]["slug"] == "acme-robotics"


def test_someone_elses_website_is_not_used(monkeypatch):
    pages = {"https://www.acmerobotics.de/karriere":
             '<html>Domain for sale <a href="https://other.jobs.personio.de/">x</a></html>'}
    monkeypatch.setattr(career, "get", lambda session, url, **k: _Resp(pages[url], url) if url in pages else None)
    monkeypatch.setattr(career.ats, "fetch_company", lambda session, c: (_ for _ in ()).throw(AssertionError("not called")))
    assert career.from_company_website(None, "Acme Robotics GmbH", "Data Analyst") == ("", "")
    assert career.company_websites("Next Kraftwerke GmbH")[0] == "https://www.nextkraftwerke.de"
    assert "https://www.next.de" not in career.company_websites("Next Kraftwerke GmbH")


def test_arbeitnow_page_gives_the_employers_apply_link():
    html = ('<html><a href="/jobs">Jobs</a><a class="btn" href="https://www.arbeitnow.com/login">Sign in</a>'
            '<a class="apply-button" href="https://picnic.recruitee.com/o/analytics-future-leaders">Apply now</a></html>')
    url = "https://www.arbeitnow.com/jobs/companies/teampicnic/analytics-24341"
    assert career.offsite_apply_link(html, url) == "https://picnic.recruitee.com/o/analytics-future-leaders"
    assert career.is_job_board(url)
    assert career.offsite_apply_link('<a href="https://www.arbeitnow.com/x">Apply</a>', url) == ""
