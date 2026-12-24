import json

from conftest import FIX

from jobhunter.collectors import arbeitsagentur, ats, email_alerts


def test_greenhouse_parse_unescapes_html():
    jobs = ats.parse_greenhouse(json.loads((FIX / "greenhouse.json").read_text()), "Acme")
    assert len(jobs) == 3
    job = jobs[0]
    assert job.title == "Data Engineer"
    assert job.location == "Berlin, Germany"
    assert job.posted_at == "2026-11-13"
    assert "<p>" not in job.description and "dbt models" in job.description


def test_lever_parse_merges_lists_and_remote():
    jobs = ats.parse_lever(json.loads((FIX / "lever.json").read_text()), "Beta")
    assert jobs[0].remote is True
    assert jobs[0].apply_url.endswith("/apply")
    assert "0-2 years" in jobs[0].description
    assert jobs[0].posted_at.startswith("2025-") or jobs[0].posted_at.startswith("2026-")


def test_ashby_skips_unlisted():
    jobs = ats.parse_ashby(json.loads((FIX / "ashby.json").read_text()), "Gamma")
    assert [j.title for j in jobs] == ["Business Intelligence & Automations Engineer"]
    assert jobs[0].location == "Berlin, Vienna"


def test_personio_parse_bytes_keeps_umlauts():
    jobs = ats.parse_personio((FIX / "personio.xml").read_bytes(), "Zeta", "zeta")
    assert jobs[0].company == "Zeta Energy° GmbH"
    assert jobs[0].location.startswith("Berlin, Hamburg, Lüneburg 0")
    assert len(jobs[0].location) > 600  # long locations must be storable (Postgres)
    assert jobs[0].url == "https://zeta.jobs.personio.de/job/555?language=en"
    assert "Power BI" in jobs[0].description
    assert jobs[0].extra["seniority"] == "entry-level"


def test_arbeitsagentur_fetch_only_details_for_kept(session):
    keep = lambda j: "Koch" not in j.title  # noqa: E731
    jobs = arbeitsagentur.fetch(session, {"queries": ["Data Engineer"], "where": "Berlin"}, keep=keep)
    assert {j.company for j in jobs} == {"Delta GmbH", "Epsilon AG"}
    detail_calls = [u for u, _ in session.calls if "jobdetails" in u]
    assert len(detail_calls) == 2
    delta = next(j for j in jobs if j.company == "Delta GmbH")
    assert delta.apply_url == "https://delta.example/jobs/42"
    assert "dbt" in delta.description


def test_email_alert_parsing():
    jobs = email_alerts.parse_alert_html((FIX / "linkedin_alert.html").read_text())
    by_site = {j.extra["site"]: j for j in jobs}
    assert set(by_site) == {"linkedin", "stepstone", "indeed"}
    li = by_site["linkedin"]
    assert li.title == "Analytics Engineer"
    assert li.company == "Omega Labs"
    assert li.url == "https://www.linkedin.com/jobs/view/4012345678/"
    assert by_site["stepstone"].company == "Sigma GmbH"
    assert by_site["indeed"].url == "https://de.indeed.com/viewjob?jk=a1b2c3d4e5f6"


def test_detect_ats():
    html = """<iframe src="https://job-boards.eu.greenhouse.io/embed/job_board?for=talonone"></iframe>
              <a href="https://jobs.lever.co/pitch/123">x</a>
              <a href="https://jobs.ashbyhq.com/flinn">y</a>
              <a href="https://acme.jobs.personio.de/job/1">z</a>"""
    found = ats.detect_ats(html)
    assert {"ats": "greenhouse", "slug": "talonone", "region": "eu"} in found
    assert {"ats": "lever", "slug": "pitch"} in found
    assert {"ats": "ashby", "slug": "flinn"} in found
    assert {"ats": "personio", "slug": "acme"} in found


def test_fetch_company_unknown_board_returns_empty(session):
    assert ats.fetch_company(session, {"name": "Nope", "ats": "greenhouse", "slug": "nope"}) == []
    assert ats.fetch_company(session, {"name": "Nope", "ats": "workday", "slug": "x"}) == []


def test_description_from_personio_job_page():
    from jobhunter.collectors import description_from_page
    text = description_from_page((FIX / "personio_job_page.html").read_text())
    assert "Datenmodelle" in text and "Deutsch- und Englischkenntnisse" in text
    assert "color:red" not in text and "var a" not in text


def test_empty_feed_description_is_filled_from_page(session, config, profile):
    from conftest import FakeResponse
    from jobhunter.collectors import collect_all
    from jobhunter.config import Settings
    from jobhunter.filters import evaluate, quick_keep

    xml = (FIX / "personio.xml").read_text().replace(
        "<jobDescriptions><jobDescription><name>Your tasks</name>", "<jobDescriptions><jobDescription><name></name>"
    )
    xml = xml.split("<jobDescriptions>")[0] + "<jobDescriptions></jobDescriptions>" + \
        xml.split("</jobDescriptions>", 1)[1]
    page = (FIX / "personio_job_page.html").read_text()
    original = session.get

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/xml"):
            return FakeResponse(text=xml)
        if "/job/555" in url:
            return FakeResponse(text=page)
        return original(url, params, headers, timeout)
    session.get = get
    config["sources"]["companies"] = [{"name": "Zeta", "ats": "personio", "slug": "zeta"}]
    config["sources"]["arbeitsagentur"]["enabled"] = False
    jobs = collect_all(Settings(config, profile), keep=quick_keep(config["search"]), session=session)
    job = next(j for j in jobs if j.title == "Junior Data Analyst")
    assert "Datenmodelle" in job.description
    assert evaluate(job, {**config["search"], "german_ads": "skip"}).excluded_reason.startswith("needs German C1")


def test_linkedin_alert_plain_text():
    jobs = email_alerts.parse_alert_text((FIX / "linkedin_alert.txt").read_text())
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Data Analyst:in", "BEW Berliner Energie und Wärme GmbH", "Berlin"),
        ("Analytics Engineer (w/m/d)", "sikwel GmbH", "Oldenburg"),
        ("Data Analytics Engineer (m/w/d)", "BV Bestseller Verlag GmbH", "Bochum"),
        ("Data Analyst (d/f/m) - Customer Service (18 months)", "mobile.de", "Berlin"),
    ]
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/4490113275/"
    assert jobs[0].external_id == "linkedin:4490113275"


def test_stepstone_alert_plain_text():
    jobs = email_alerts.parse_alert_text((FIX / "stepstone_alert.txt").read_text())
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Junior Data Engineer (m/w/d)", "Sigma Analytics GmbH", "Berlin-Mitte"),
        ("BI Analyst (m/w/d)", "Tau AG", "Berlin"),
        ("Data Analyst (m/w/d)", "Omega GmbH", "Potsdam"),
    ]
    assert all(j.url.startswith("https://click.stepstone.de/") for j in jobs)
    # the same job in tomorrow's email (different tracking link) gets the same id
    again = email_alerts.parse_alert_text(
        (FIX / "stepstone_alert.txt").read_text().replace("tracking-1", "tracking-2"))
    assert again[0].external_id == jobs[0].external_id


def test_email_jobs_then_filtered_by_city(config):
    from jobhunter.filters import filter_jobs
    jobs = email_alerts.parse_alert_text((FIX / "linkedin_alert.txt").read_text())
    berlin_only = dict(config["search"], anywhere_in_germany=False)
    kept, _ = filter_jobs(jobs, berlin_only)
    assert {j.company for j in kept} == {"BEW Berliner Energie und Wärme GmbH", "mobile.de"}
    kept, _ = filter_jobs(jobs, dict(config["search"], anywhere_in_germany=True))
    assert len(kept) == 4  # Oldenburg and Bochum are fine too


def test_arbeitnow_parse_and_paging(session):
    from jobhunter.collectors import arbeitnow
    jobs = arbeitnow.fetch(session, {"max_pages": 5})
    assert [j.title for j in jobs] == ["Data Engineer (m/f/d)", "Sales Manager"]
    job = jobs[0]
    assert job.company == "Planet A Ventures" and job.location == "Berlin"
    assert job.url.startswith("https://www.arbeitnow.com/")      # link back to Arbeitnow, as they ask
    assert "dbt" in job.description and job.posted_at.startswith("2025-")
    assert sum("arbeitnow" in u for u, _ in session.calls) == 2   # followed links.next once, then stopped


def test_linkedin_alert_jobs_get_their_ad_text(monkeypatch):
    import jobhunter.collectors as col
    seen = []
    class Resp:
        text = ('<html><body><div class="show-more-less-html__markup">We build pipelines with Python, '
                'SQL, dbt and Airflow on PostgreSQL. English is our working language. ' + 'x ' * 40 + '</div></body></html>')
    monkeypatch.setattr(col, "get", lambda session, url, **kw: seen.append(url) or Resp())
    monkeypatch.setattr(col.time, "sleep", lambda s: None)
    text = col.description_for(None, "https://www.linkedin.com/jobs/view/4489745117/")
    assert seen == ["https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4489745117"]
    assert "dbt and Airflow" in text
    assert col.LINKEDIN_JOB.search("https://www.linkedin.com/comm/jobs/view/data-engineer-at-x-4490612550?trk=1")


def test_databerlin_list_and_detail():
    from pathlib import Path
    from jobhunter.collectors import databerlin
    fx = Path(__file__).parent / "fixtures"
    jobs = databerlin.parse_list((fx / "databerlin_list.html").read_text())
    assert [j.external_id for j in jobs] == ["data-engineer-at-talonone", "senior-data-engineer-at-kpler",
                                             "analytics-engineer-at-acme-gmbh"]
    first = jobs[0]
    assert (first.title, first.company, first.url) == ("Data Engineer", "Talon.One",
                                                      "https://databerlin.net/jobs/data-engineer-at-talonone")
    assert "Berlin" in first.location and "London" in jobs[1].location and jobs[2].remote
    text, apply, company = databerlin.parse_detail((fx / "databerlin_detail.html").read_bytes())
    assert "Airflow, dbt and PostgreSQL" in text
    assert apply == "https://boards.greenhouse.io/embed/job_app?for=talonone&token=5035728101"
    assert company == "Talon.One"
    assert databerlin._company_from_slug("analytics-engineer-at-about-you-6") == "About You"
    assert "München" in databerlin.parse_list("<a href='/jobs/x-at-y'>Data Engineer</a><span>München</span>".encode())[0].location


def test_company_spelling_variants_are_the_same_job():
    from jobhunter.dedupe import same_job
    assert same_job("Talon.One", "Data Engineer", "Talonone", "Data Engineer")


def test_glassdoor_alert_email():
    from pathlib import Path
    from jobhunter.collectors.email_alerts import parse_glassdoor_html
    jobs = parse_glassdoor_html((Path(__file__).parent / "fixtures" / "glassdoor_alert.html").read_text())
    assert [(j.company, j.title, j.location) for j in jobs] == [
        ("Holtzbrinck Buchverlage GmbH", "(Senior) Data Analyst (m/w/d)", "Hamburg"),
        ("DYMATRIX", "Data Scientist (all genders)", "Berlin")]
    assert jobs[0].url == "https://www.glassdoor.de/job-listing/j?jl=1010324386036"


def test_amazon_search_results():
    from jobhunter.collectors import amazon
    data = {"jobs": [{"id_icims": "301", "title": "Data Engineer, AWS", "company_name": "Amazon Web Services",
                      "job_path": "/en/jobs/301/data-engineer", "normalized_location": "Berlin, BE, DEU",
                      "description": "<p>Build pipelines with Python and SQL.</p>",
                      "basic_qualifications": "- SQL", "posted_date": "November 17, 2026"}]}
    job = amazon.parse(data)[0]
    assert (job.company, job.title, job.url) == ("Amazon Web Services", "Data Engineer, AWS",
                                                "https://www.amazon.jobs/en/jobs/301/data-engineer")
    assert "Python and SQL" in job.description and "Berlin" in job.location


def test_databerlin_page_parts_do_not_hide_german_ads():
    from jobhunter.collectors.databerlin import main_ad_text
    from jobhunter.filters import written_in_german
    ad = ("Data Engineer (m/w/d) Datenmanagement. " + "Wir suchen Data Engineers, die mit Neugier und Teamgeist unsere "
          "Datenprozesse voranbringen. Du bringst Erfahrung mit Datenbanken und ETL-Prozessen mit. " * 4)
    page = ("← All jobs " + ad + " Apply Now ☆ Tailor my CV to this job Copies a prompt with this job's details "
            "and your saved CV. Report an issue Salary and Benefits " + "This role vs. typical in Berlin. " * 30)
    assert written_in_german(main_ad_text(page))
    assert "Tailor my CV" not in main_ad_text(page)


# ---- job-board alert emails (jobvector, Jobware, kimeta, Interamt, ...) ----
BOARD_EMAIL = """<html><body><table>
<tr><td><a href="https://www.jobvector.de/">jobvector</a> <a href="https://www.jobvector.de/login">Login</a></td></tr>
<tr><td><p>Hallo Nanda, hier sind 3 neue Jobs für deinen Suchauftrag:</p></td></tr>
<tr><td><a href="https://click.jobvector.de/t/abc?u=job-1">Data Engineer (m/w/d)</a><br>Acme GmbH<br>Berlin<br>Vollzeit</td></tr>
<tr><td><b>Analytics Engineer (m/w/d)</b><br>Beta AG<br>Hamburg<br>
    <a href="https://www.jobvector.de/job/analytics-engineer-123">Zur Stellenanzeige</a></td></tr>
<tr><td><a href="https://click.jobvector.de/t/def?u=job-3">BI Developer (m/w/d)</a><br>Gamma SE<br>Remote</td></tr>
<tr><td><a href="https://www.jobvector.de/jobs/">Alle Jobs anzeigen</a> · <a href="https://www.jobvector.de/abmelden">Jobmail abbestellen</a>
    · <a href="https://www.jobvector.de/datenschutz">Datenschutz</a> · <a href="https://www.facebook.com/jobvector">Facebook</a></td></tr>
</table></body></html>"""


def test_board_alert_email_finds_jobs_and_skips_navigation():
    from jobhunter.collectors.email_alerts import board_for_sender, parse_board_html
    assert board_for_sender("jobvector Jobmail <jobmail@jobvector.de>") == "jobvector"
    assert board_for_sender("Interamt <noreply@interamt.de>") == "interamt"
    assert board_for_sender("LinkedIn <jobalerts-noreply@linkedin.com>") == ""
    jobs = {j.title: j for j in parse_board_html(BOARD_EMAIL, "jobvector")}
    assert set(jobs) == {"Data Engineer (m/w/d)", "Analytics Engineer (m/w/d)", "BI Developer (m/w/d)"}
    assert jobs["Data Engineer (m/w/d)"].company == "Acme GmbH"
    assert jobs["Data Engineer (m/w/d)"].location == "Berlin"
    assert jobs["Analytics Engineer (m/w/d)"].url.endswith("analytics-engineer-123")   # title above the button
    assert jobs["BI Developer (m/w/d)"].extra == {"site": "jobvector", "needs_review": True}
    assert all(j.source == "email" for j in jobs.values())


def test_every_new_board_is_in_the_example_senders(config):
    from jobhunter.collectors.email_alerts import BOARD_SENDERS
    import yaml
    from pathlib import Path
    india = yaml.safe_load((Path(__file__).parents[1] / "config" / "config.india.example.yaml").read_text(encoding="utf-8"))
    senders = " ".join(config["sources"]["email_alerts"]["senders"] + india["sources"]["email_alerts"]["senders"])
    for key in BOARD_SENDERS:
        assert key in senders, key


def test_board_job_whose_link_contains_its_title_is_kept():
    from jobhunter.collectors.email_alerts import parse_board_html
    html = '<table><tr><td><a href="https://www.jobware.de/job/data-engineer-12345">Data Engineer</a>' \
           '<br>Delta GmbH<br>Köln</td></tr></table>'
    jobs = parse_board_html(html, "jobware")
    assert [(j.title, j.company, j.location) for j in jobs] == [("Data Engineer", "Delta GmbH", "Köln")]


def test_confirmation_emails_from_job_boards_create_no_fake_jobs():
    """The double opt-in emails (jobvector, yourfirm, kimeta, Karriere im Familienunternehmen) hold only
    confirm / delete / browser links, which must never become jobs."""
    from jobhunter.collectors.email_alerts import board_for_sender, parse_board_html
    html = """<table><tr><td><a href="https://www.jobvector.de/">jobvector.de</a></td></tr>
    <tr><td><h1>Bestätige deine JobMail</h1><p>Du hast unsere jobmail abonniert. Filter: data-engineer</p>
    <a href="https://www.jobvector.de/myjobvector/jobmails/?jobmail_confirmation_token=x">JobMail bestätigen</a></td></tr>
    <tr><td><a href="https://ffcejdf.r.af.d.sendibt2.com/tr/cl/abc">Im Browser öffnen</a>
    <a href="https://ffcejdf.r.af.d.sendibt2.com/tr/cl/def">Bestätigen und Jobmail aktivieren*</a></td></tr>
    <tr><td><a href="https://www.kimeta.de/api/jobalert-confirm?x=1">Job-Alert aktivieren</a>
    <a href="https://www.kimeta.de/api/jobalert-delete?x=1">Job-Alert löschen</a></td></tr>
    <tr><td><a href="https://api.entrepreneursclub.eu/kifu/de/job-alert/subscribe/abc">Job Alert bestätigen</a></td></tr>
    <tr><td><a href="https://www.yourfirm.de/datenschutz/">Datenschutz</a> | <a href="https://www.yourfirm.de/impressum/">Impressum</a></td></tr>
    </table>"""
    for site in ("jobvector", "yourfirm", "kimeta", "karriere-familienunternehmen"):
        assert parse_board_html(html, site) == [], site
    assert board_for_sender("Karriere im Familienunternehmen <jobs@entrepreneursclub.eu>") == "karriere-familienunternehmen"


YOURFIRM_TEXT = """[Im Browser öffnen](https://ffcejdf.r.af.d.sendibt2.com/tr/mr/abc)

Jetzt kann deine Jobsuche durchstarten – mit deiner ganz persönlichen Jobmail.

[Head of Data / AI Governance Consulting (m/w/d)](https://www.yourfirm.de/job/detail/YF-53087?utm_source=jobemail&utm_medium=email)

SoftProject GmbH

Ettlingen

[Datenschutzkoordinator/in im zentralen Qualitätsmanagement (m/w/d) in Teilzeit](https://www.yourfirm.de/job/detail/YF-53969?utm_source=jobemail)

Caritasverband Offenbach/Main e.V.

Offenbach am Main

[Chapter Lead (m/w/d) Data Reporting](https://www.yourfirm.de/job/detail/SDE-132932?utm_source=jobemail)

SIGNAL IDUNA Gruppe

Dortmund, Hamburg

[ **Alle passenden Jobs**](https://www.yourfirm.de/suche/all/?fulltext=Data "Passende Stellen")

**Suchprofil****:**
Suchbegriff(e): Data

[Datenschutz](https://www.yourfirm.de/datenschutz/ "Datenschutz") | [Impressum](https://www.yourfirm.de/impressum/ "Impressum")

[Abmelden und Verwalten von Jobs per Mail](https://www.yourfirm.de/mail-unsubscribe/?jpmHash=x "Abmelden")"""


def test_yourfirm_plain_text_alert_gives_company_location_and_clean_link():
    from jobhunter.collectors.email_alerts import parse_board_text
    jobs = parse_board_text(YOURFIRM_TEXT, "yourfirm")
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Head of Data / AI Governance Consulting (m/w/d)", "SoftProject GmbH", "Ettlingen"),
        ("Datenschutzkoordinator/in im zentralen Qualitätsmanagement (m/w/d) in Teilzeit",
         "Caritasverband Offenbach/Main e.V.", "Offenbach am Main"),
        ("Chapter Lead (m/w/d) Data Reporting", "SIGNAL IDUNA Gruppe", "Dortmund, Hamburg"),
    ]
    assert jobs[0].url == "https://www.yourfirm.de/job/detail/YF-53087"


def test_arbeitsagentur_v6_posting_date():
    """Real v6 field names, checked against the live API on 23 Nov 2026."""
    from jobhunter.collectors.arbeitsagentur import parse_search, posted_date
    data = {"stellenangebote": [{"referenznummer": "10001-123-S", "stellenangebotsTitel": "Data Engineer (m/w/d)",
                                 "firma": "Acme GmbH", "datumErsteVeroeffentlichung": "2026-11-23",
                                 "aenderungsdatum": "2026-11-23T07:41:19.817"}]}
    jobs = parse_search(data)
    assert jobs and jobs[0].posted_at == "2026-11-23"
    assert posted_date({"aktuelleVeroeffentlichungsdatum": "2026-11-20"}) == "2026-11-20"
    assert posted_date({"veroeffentlichungszeitraum": {"von": "2026-11-19"}}) == "2026-11-19"
    assert posted_date({"eintrittsdatum": "2027-01-01"}) == ""          # start date is not the posting date


def test_board_alerts_jobvector_kimeta_and_confirmation_links():
    from jobhunter.collectors.email_alerts import parse_board_html
    jobvector = """<table><tr><td><a href="https://www.jobvector.de/jobs/data-analyst/?jobId=31dd&utm_source=x">
      <div>Data Analyst - Wettbewerbsanalyse (m/w/d)</div><div>AbbVie Deutschland GmbH &amp; Co. KG</div>
      <div>88.546 €/Jahr (geschätzt)</div><div>Wiesbaden</div></a></td></tr>
      <tr><td><a href="https://www.jobvector.de/jobs/data-engineer/?jobId=70c9"><div>Schnellbewerbung</div>
      <div>Data Engineer - Data Pipelines (m/f/d)</div><div>Alden Scientific Immune GmbH</div>
      <div>61.842 €/Jahr (geschätzt)</div><div>Dortmund</div></a></td></tr>
      <tr><td><a href="https://www.jobvector.de/myjobvector/jobmails/?token=1">JobMail abbestellen</a></td></tr></table>"""
    jobs = {j.title: j for j in parse_board_html(jobvector, "jobvector")}
    assert set(jobs) == {"Data Analyst - Wettbewerbsanalyse (m/w/d)", "Data Engineer - Data Pipelines (m/f/d)"}
    j = jobs["Data Engineer - Data Pipelines (m/f/d)"]
    assert (j.company, j.location) == ("Alden Scientific Immune GmbH", "Dortmund")
    assert jobs["Data Analyst - Wettbewerbsanalyse (m/w/d)"].location == "Wiesbaden"
    rec = parse_board_html('<a href="https://www.jobvector.de/myjobvector/recommendations?jobId=6a04"><div>'
                           'Data Analyst - BI / Tableau (m/w/d)</div><div>61.378</div><div>€/Jahr (geschätzt)</div>'
                           '<div>Sankt Ingbert</div></a>', "jobvector")
    assert (rec[0].company, rec[0].location) == ("", "Sankt Ingbert")

    kimeta = """<table><tr><td>Data Engineer Bereich Shared Service Center IT (m/w/d)
      <a href="https://www.kimeta.de/job?id=995759182&utm_source=Jobemail"><img src="x.png"></a></td></tr>
      <tr><td></td></tr><tr><td>Liebherr-Components Biberach GmbH</td><td>Biberach</td></tr></table>
      <table><tr><td><a href="https://www.kimeta.de/job?id=995760128">(Senior) Data Architect &amp; Engineer SAP (m/w/d)</a>
      </td></tr><tr><td>Ernsting's family</td><td>|</td><td>Coesfeld-Lette bei Münster</td></tr></table>"""
    got = {j.title: (j.company, j.location) for j in parse_board_html(kimeta, "kimeta")}
    assert got["(Senior) Data Architect & Engineer SAP (m/w/d)"] == ("Ernsting's family", "Coesfeld-Lette bei Münster")

    confirm = '<a href="https://www.empfehlungsbund.de/email-job-abo/x/confirm">E-Mail-Adresse bestätigen und Job-Newsletter aktivieren</a>'
    assert parse_board_html(confirm, "empfehlungsbund") == []


def test_every_known_job_site_is_read_even_if_config_lists_few():
    from jobhunter.collectors.email_alerts import all_senders
    s = all_senders({"senders": ["my-own-site.de"]})
    assert s[0] == "my-own-site.de" and "germantechjobs" in s and "absolventa" in s and len(s) == len(set(s))


# ---- 24 Dec 2026: alert emails gave wrong company names (they go into the cover letter and the duplicate check)
LINKEDIN_SINGLE = """Hi Alex,
Stromnetz Berlin GmbH is hiring for a Datenanalyst*in/ Datenstrateg*in role. This is based on your alert for “Bi developer”.
Datenanalyst*in/ Datenstrateg*in
Stromnetz Berlin GmbH
Berlin
View job: https://www.linkedin.com/comm/jobs/view/4499972855/?trackingId=abc&refId=def

---------------------------------------------------------

Data Engineer (m/w/d)
Tchibo
Hamburg
View job: https://www.linkedin.com/comm/jobs/view/4488897704/?trackingId=ghi
"""
INDEED_ALERT = """Indeed Job Alert
4 new Product Analyst jobs in Berlin

Jobs 1-4 of 4 new jobs
See matching results on Indeed: https://de.indeed.com/jobs?q=Product+Analyst&l=Berlin

Senior Product Analyst
Lieferando - Berlin-Kreuzberg
Easily apply
We are seeking a Senior Product Analyst to lead the measurement strategy for our Courier App.
Just posted
https://de.indeed.com/rc/clk/dl?jk=f2c67bf52047a188&from=ja

Business Analyst (m/w/d) Leistungen
AOK Systems GmbH - Berlin
Unterstützung und Durchführung interner Testverfahren im Rahmen der Qualitätssicherung.
1 day ago
https://de.indeed.com/rc/clk/dl?jk=339b443f14f27040&from=ja

Data Analyst (w/m/d)
Fielmann AG - Hamburg
Als Data Analyst (w/m/d) übersetzt du komplexe Daten in klare Insights.
Just posted
https://de.indeed.com/rc/clk/dl?jk=108611787ea54ddf&from=ja

Werkstudent Data (m/w/d)
Müller-Lüdenscheidt GmbH & Co. KG
Potsdam
https://de.indeed.com/rc/clk/dl?jk=aaaa11112222bbbb&from=ja
"""


def test_the_first_job_of_a_linkedin_alert_has_its_own_title_and_company():
    from jobhunter.collectors.email_alerts import parse_alert_text
    first, second = parse_alert_text(LINKEDIN_SINGLE)
    assert (first.title, first.company, first.location) == \
        ("Datenanalyst*in/ Datenstrateg*in", "Stromnetz Berlin GmbH", "Berlin")
    assert (second.title, second.company, second.location) == ("Data Engineer (m/w/d)", "Tchibo", "Hamburg")


def test_indeed_alerts_give_company_and_town_not_the_ad_snippet():
    from jobhunter.collectors.email_alerts import parse_alert_text
    jobs = {j.title: j for j in parse_alert_text(INDEED_ALERT)}
    a = jobs["Senior Product Analyst"]
    assert (a.company, a.location) == ("Lieferando", "Berlin-Kreuzberg")
    b = jobs["Business Analyst (m/w/d) Leistungen"]
    assert (b.company, b.location) == ("AOK Systems GmbH", "Berlin")
    c = jobs["Data Analyst (w/m/d)"]
    assert (c.company, c.location) == ("Fielmann AG", "Hamburg")
    d = jobs["Werkstudent Data (m/w/d)"]                     # no ' - town' on the company line: nothing is cut off
    assert (d.company, d.location) == ("Müller-Lüdenscheidt GmbH & Co. KG", "Potsdam")


def test_a_company_written_as_at_x_in_is_cleaned():
    from jobhunter.collectors.email_alerts import tidy_company
    assert tidy_company("at Riverty in") == "Riverty"
    assert tidy_company("bei Zalando SE") == "Zalando SE"
    assert tidy_company("Attensi") == "Attensi" and tidy_company("Beiersdorf AG") == "Beiersdorf AG"
    assert tidy_company("Insider Inc") == "Insider Inc"
