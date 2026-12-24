import pytest

from jobhunter.filters import (evaluate, filter_jobs, min_years_required, required_german_level,
                               written_in_german)
from jobhunter.models import Job


@pytest.mark.parametrize("text, level", [
    ("Fluent German and English are required.", "C1"),
    ("You speak German at C1 level.", "C1"),
    ("Sehr gute Deutschkenntnisse in Wort und Schrift.", "C1"),
    ("Fließend Deutsch und gutes Englisch.", "C1"),
    ("Good command of German is required.", "B2"),
    ("German (B2) required.", "B2"),
    ("German is a plus.", ""),
    ("Fluent German is nice to have.", ""),
    ("Deutschkenntnisse sind von Vorteil.", ""),
    ("Our working language is English.", ""),
    ("You will work with our partners in Germany.", ""),
])
def test_required_german_level(text, level):
    assert required_german_level(text)[0] == level


def test_written_in_german():
    de = ("Wir suchen dich für unser Team. Du arbeitest mit SQL und bist die Schnittstelle zu den Fachbereichen "
          "und hast Freude an der Arbeit im Team und mit uns. ") * 4
    en = ("We are looking for you to join our team and work with SQL as the interface to our business teams "
          "and you enjoy working in a team with us. ") * 4
    assert written_in_german(de)
    assert not written_in_german(en)


@pytest.mark.parametrize("text, years", [
    ("2-4 years of experience in data engineering", 2),
    ("At least 5+ years experience with Python", 5),
    ("Mindestens 3 Jahre Berufserfahrung", 3),
    ("Founded 10 years ago, we serve customers.", None),
])
def test_min_years(text, years):
    assert min_years_required(text) == years


def _job(title="Data Engineer", desc="", location="Berlin", **kw):
    return Job(source="t", external_id=title, company="X", title=title, url="u", location=location,
               description=desc, **kw)


GOOD = ("Our working language is English. Build dbt models, SQL, Airflow, Docker, PostgreSQL pipelines, "
        "data quality checks and ETL. 1-2 years of experience. ") * 3


def test_evaluate_drops_senior_title(config):
    assert "senior" in evaluate(_job("Senior Data Engineer", GOOD), config["search"]).excluded_reason


def test_evaluate_drops_german_required(config):
    job = evaluate(_job(desc=GOOD + " Fluent German is required."), {**config["search"], "german_ads": "skip"})
    assert job.german_required and job.excluded_reason.startswith("needs German C1")


def test_evaluate_keeps_and_scores(config):
    job = evaluate(_job("Junior Data Engineer", GOOD), config["search"])
    assert job.excluded_reason == ""
    assert job.score >= 70
    assert {"dbt", "airflow", "sql"} <= set(job.matched_skills)


def test_evaluate_location_berlin_only(config):
    cfg = dict(config["search"], anywhere_in_germany=False)
    assert evaluate(_job(desc=GOOD, location="New York, United States"), cfg).excluded_reason
    assert evaluate(_job(desc=GOOD, location="Munich"), cfg).excluded_reason
    assert not evaluate(_job(desc=GOOD, location="Remote - Germany"), cfg).excluded_reason
    assert not evaluate(_job(desc=GOOD, location="Munich", remote=True), cfg).excluded_reason


def test_evaluate_location_anywhere_in_germany(config):
    cfg = dict(config["search"], anywhere_in_germany=True)
    for city in ("Munich", "München", "Hamburg", "Oldenburg", "Bochum", "Frankfurt am Main", "Remote - Germany",
                 "Berlin, Vienna", "Bundesweit"):
        assert not evaluate(_job(desc=GOOD, location=city), cfg).excluded_reason, city
    for city in ("New York, United States", "London, UK", "Vienna", "Wien, Österreich", "Amsterdam",
                 "Zürich, Schweiz", "Remote - Poland"):
        assert evaluate(_job(desc=GOOD, location=city), cfg).excluded_reason, city


def test_evaluate_years(config):
    job = evaluate(_job(desc=GOOD.replace("1-2 years", "6+ years")), config["search"])
    assert "6+ years" in job.excluded_reason


def test_email_jobs_without_description_are_kept(config):
    kept, dropped = filter_jobs([_job("Analytics Engineer", "")], config["search"])
    assert len(kept) == 1 and not dropped


def test_schedule_catches_up_after_laptop_was_off():
    from datetime import datetime
    from jobhunter.__main__ import due_today
    assert not due_today(datetime(2026, 11, 18, 7, 59), "08:00", "2026-11-17")   # too early
    assert due_today(datetime(2026, 11, 18, 8, 0), "08:00", "2026-11-17")        # on time
    assert due_today(datetime(2026, 11, 18, 11, 30), "08:00", "2026-11-17")      # laptop opened late
    assert not due_today(datetime(2026, 11, 18, 15, 0), "08:00", "2026-11-18")   # already ran today


def test_app_password_spaces_and_quotes_removed(monkeypatch):
    from jobhunter.config import Settings
    monkeypatch.setenv("GMAIL_APP_PASSWORD", '"abcd efgh ijkl mnop"\r')
    monkeypatch.setenv("GMAIL_ADDRESS", " me@example.com ")
    s = Settings(config={}, profile={})
    assert s.env("GMAIL_APP_PASSWORD") == "abcdefghijklmnop"
    assert s.env("GMAIL_ADDRESS") == "me@example.com"


def test_documents_made_in_docker_are_found_locally(tmp_path, monkeypatch):
    from jobhunter import __main__ as cli
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    (tmp_path / "2026-11-17_Acme_Data_Engineer").mkdir()
    cv = tmp_path / "2026-11-17_Acme_Data_Engineer" / "CV.pdf"
    cv.write_bytes(b"%PDF")
    assert cli.local_path("/app/output/2026-11-17_Acme_Data_Engineer/CV.pdf") == cv
    assert cli.local_path(str(cv)) == cv
    assert not cli.local_path("/app/output/missing/CV.pdf").exists()


def test_every_30_minutes():
    from datetime import datetime
    from jobhunter.__main__ import due_interval
    now = datetime(2026, 11, 18, 10, 0)
    assert due_interval(now, 30, "")                              # never ran
    assert due_interval(now, 30, "2026-11-18")                    # old date-only marker
    assert not due_interval(now, 30, "2026-11-18T09:45")          # 15 min ago
    assert due_interval(now, 30, "2026-11-18T09:30")              # 30 min ago
    assert due_interval(now, 30, "2026-11-17T22:10")              # laptop was off overnight


def test_match_score_ranks_like_a_recruiter(config):
    cfg = config["search"]
    ideal = _job("Junior Data Engineer", "Our working language is English. You build ETL pipelines in Python and SQL, "
                 "model data with dbt on PostgreSQL, orchestrate with Airflow and run everything in Docker. "
                 "0-2 years of experience.")
    partial = _job("Data Engineer", "Ingestion from Postgres to BigQuery. Must have: Airflow, Dagster, or similar; "
                   "Kubernetes; PostgreSQL; dbt. Nice to have: Kafka, Google Cloud Platform. 2-4 years experience.")
    cloud = _job("Data Engineer", "Build pipelines with Spark, Kafka and Databricks on AWS with Terraform. "
                 "Python and SQL required. 3 years experience. English speaking team.")
    scores = [evaluate(j, cfg).score for j in (ideal, partial, cloud)]
    assert scores[0] >= 90
    assert scores[0] > scores[1] > scores[2]


def test_alternatives_and_nice_to_haves_are_not_full_gaps(config):
    cfg = config["search"]
    job = evaluate(_job("Data Engineer", "You orchestrate with Airflow, Dagster or similar. SQL and dbt. "
                        "Kafka is a plus."), cfg)
    assert "dagster" not in job.extra["missing_skills"]          # alternative to Airflow, which you have
    assert "kafka" in job.extra["missing_skills"]                # optional, but still listed as a gap
    assert job.score >= 80


def test_european_cities_outside_germany_are_dropped(config):
    cfg = dict(config["search"], anywhere_in_germany=True)
    for loc in ("Bordeaux", "Drachten, Friesland, Nederland", "Graz", "Kraków"):
        assert evaluate(_job("Data Engineer", "SQL Python", location=loc), cfg).excluded_reason, loc
    for loc in ("Cologne", "Berlin", "Freiburg im Breisgau", "Germany"):
        assert not evaluate(_job("Data Engineer", "SQL Python", location=loc), cfg).excluded_reason, loc


RITTAL = """Completed studies in (business) informatics, statistics, data science or quantitatively oriented economics or comparable qualification
Professional experience in Business Intelligence, Data Analytics or Data Science, ideally in B2B sales, marketing or e-commerce
Good SQL and Python skills; experience with automated ETL processes, confident use of SSMS, experience with Windows VMs
Solid experience with Power BI in complex data models and KPI dashboards; SAP BW, SAP Datasphere/SAC, GA4 and Contentsquare are desirable.
Excellent German and English skills, both spoken and written.
Strong analytical skills, good understanding of complex relationships
Communication and teamwork skills as well as entrepreneurial thinking"""


def test_rittal_ad_shows_what_is_missing_and_scores_honestly():
    from jobhunter.filters import evaluate
    from jobhunter.models import Job
    cfg = {"title_keywords": ["data analyst", "business intelligence"], "locations": ["germany"],
           "german_level": "A2",
           "skills": {"sql": 3, "python": 2, "power bi": 1, "etl": 2, "dbt": 3, "airflow": 3}}
    job = evaluate(Job(source="email", external_id="r", company="Rittal", title="Data Analyst Business Intelligence (m/w/d)",
                       url="u", location="Herborn, Germany", description=RITTAL), cfg)
    missing = job.extra["missing_skills"]
    for tool in ("ssms", "windows vms", "sap bw", "datasphere", "ga4", "contentsquare"):
        assert tool in missing, tool
    assert "ssms" in job.extra["missing_must"]                  # "confident use of SSMS"
    assert "ga4" not in job.extra["missing_must"]               # "are desirable"
    assert job.extra.get("german", "").startswith("C1")         # "Excellent German"
    assert "sap" not in missing                                 # counted once, as "sap bw"
    assert job.score <= 60


def test_years_written_as_words():
    from jobhunter.filters import min_years_required as years
    assert years("Mindestens drei Jahre Erfahrung im Data Engineering") == 3
    assert years("zwei bis drei Jahre Berufserfahrung") == 2
    assert years("two to three years of experience") == 2
    assert years("Erfahrung mit mindestens einer Cloud-Plattform (AWS, Azure oder GCP)") is None


def test_cloud_alternatives_you_have_are_not_missing():
    from jobhunter.filters import evaluate
    from jobhunter.models import Job
    ad = "Erfahrung mit mindestens einer Cloud-Plattform (AWS, Azure oder GCP). Snowflake und Datavault Builder."
    job = evaluate(Job(source="email", external_id="s", company="sonotact", title="Data Engineer", url="u",
                       location="Germany", description=ad),
                   {"title_keywords": ["data engineer"], "locations": ["germany"], "skills": {"google cloud": 2}})
    assert "aws" not in job.extra["missing_skills"] and "azure" not in job.extra["missing_skills"]
    assert {"snowflake", "datavault builder"} <= set(job.extra["missing_skills"])


def test_us_locations_are_abroad():
    from jobhunter.filters import location_matches
    from jobhunter.models import Job
    cfg = {"locations": ["germany", "remote"], "anywhere_in_germany": True}
    for loc in ("US", "Remote - US", "Remote (US)"):
        assert location_matches(Job(source="x", external_id="1", company="c", title="t", url="u", location=loc), cfg)
    assert not location_matches(Job(source="x", external_id="1", company="c", title="t", url="u", location="Berlin"), cfg)


def test_german_ads_up_to_b2_hides_c1_ads():
    from jobhunter.filters import evaluate
    from jobhunter.models import Job
    ad = "Wir suchen dich. Sehr gute Deutschkenntnisse (C1) in Wort und Schrift sind erforderlich. SQL und Python."
    job = Job(source="x", external_id="1", company="c", title="Data Analyst", url="u", location="Berlin", description=ad * 3)
    cfg = {"title_keywords": ["data analyst"], "locations": ["berlin"], "german_level": "A2", "german_ads_up_to": "B2"}
    assert evaluate(job, cfg).excluded_reason.startswith("needs German C1")


def test_more_fluent_german_wordings_count_as_c1():
    from jobhunter.filters import required_german_level
    for text in ["Excellent written and spoken German and English.", "Very good command of German is a must.",
                 "You speak excellent English and German.", "Sehr gute Englisch- und Deutschkenntnisse",
                 "Fließende Englisch- und Deutschkenntnisse in Wort und Schrift"]:
        assert required_german_level(text)[0] == "C1", text
    assert required_german_level("Good German skills required.")[0] == "B2"
    assert required_german_level("German is a plus.")[0] == ""


def test_cookie_banner_is_not_ad_text():
    from jobhunter.models import Job
    junk = ("Über Cookies: Wir und unsere 54 Partner verarbeiten Ihre Daten. Einwilligung jederzeit ändern. "
            "Alle zulassen. Anmelden. Favoriten. Teilen auf Facebook, LinkedIn, WhatsApp, Xing. Impressum AGB "
            "Datenschutzerklärung. Benefits: Kantine, Parkplatz, Leasing-Bikes, Obstkorb und Snacks für alle. " * 2)
    assert Job(source="s", external_id="1", title="Data Analyst", company="C", location="Berlin", url="u",
               description=junk).description == ""
    real = ("Deine Aufgaben: Berichte in Power BI. Dein Profil: Studium und Erfahrung mit SQL. " * 4 +
            "Cookies Datenschutz Impressum AGB Facebook LinkedIn Xing")
    assert Job(source="s", external_id="2", title="Data Analyst", company="C", location="Berlin", url="u",
               description=real).description


def test_everyday_tools_do_not_block_a_job():
    from jobhunter.aicheck import learnable, summary, verdict
    assert learnable("Experience with Jira and Confluence") and learnable("Agile/Scrum methods") and learnable("Git")
    assert not learnable("Python") and not learnable("Experience with Jira and Python") and not learnable("Power BI")
    r = {"requirements": [{"skill": "Python", "required": True, "candidate_has": True},
                          {"skill": "Jira", "required": True, "candidate_has": False}], "min_years": 1,
         "german_level": "none"}
    search = {"max_years_experience": 2}
    v = verdict(r, search)
    assert not v["skip"] and v["to_learn"] == ["Jira"]
    assert "All required skills: yes" in summary(r, search) and "to learn on the job: Jira" in summary(r, search)
    assert verdict(r, {**search, "learnable_defaults": False})["skip"]            # can be switched off


def test_benefit_years_are_not_an_experience_requirement():
    from jobhunter.filters import min_years_required
    assert min_years_required("- Experience building data models in Snowflake and dbt. 🌴 Break4me: 1-month "
                              "sabbatical after 3 years of service 🔗 Referral Bonus") is None
    assert min_years_required("You have 3+ years of experience with Python.") == 3
    assert min_years_required("3 years of experience in data engineering") == 3


# ---- 24 Dec 2026: 11 jobs that ask for German B2 were skipped as "needs German C1"
def test_a_stated_german_level_wins_over_words_like_fluent():
    from jobhunter.filters import required_german_level as level
    assert level("Fluency in German (B2 level or higher) and functional English skills.")[0] == "B2"
    assert level("Proficiency in German at a B2 level or higher to ensure success in the training modules.")[0] == "B2"
    assert level("Fluency in German at a minimum of B2 level to ensure successful participation.")[0] == "B2"
    assert level("Fließend Deutsch (B2) und Englisch")[0] == "B2"
    assert level("German B1, fluent English required")[0] == "B1"


def test_the_level_of_english_is_not_taken_for_german():
    from jobhunter.filters import required_german_level as level
    assert level("You are fluent in English, both written and spoken, at C1 level and German at B2 level.")[0] == "B2"
    assert level("Englisch C1 und Deutsch")[0] == ""
    assert level("English (B2) and German (C1) are required.")[0] == "C1"


def test_german_levels_that_were_read_correctly_still_are():
    from jobhunter.filters import required_german_level as level
    assert level("Sehr gute Deutschkenntnisse (mindestens C1-Niveau, verhandlungssicher) sowie gute "
                 "Englischkenntnisse (mindestens B2-Niveau, fließend)")[0] == "C1"
    assert level("verhandlungssichere Sprachkenntnisse in Deutsch (C1) und Englisch (B2)")[0] == "C1"
    assert level("Sprache: Deutsch - Fließend (C1), Englisch - Fließend (C1)")[0] == "C1"
    assert level("Deutschkenntnisse auf C1/C2 Niveau")[0] == "C1"        # either is fine for them: C1 is the floor
    assert level("C1 German is required.")[0] == "C1"
    assert level("Very good German, good English.")[0] == "C1"            # no level stated: the words decide
    assert level("Fließend Englisch und Deutsch in Wort und Schrift")[0] == "C1"


def test_confident_german_counts_as_above_b2():
    """Muse skipped these by hand (Dec 2026): 'sicher auf Deutsch kommunizieren' is more than B2."""
    from jobhunter.filters import required_german_level as level
    assert level("Du kannst sicher auf Deutsch und Englisch kommunizieren.")[0] == "C1"
    assert level("Sichere Deutschkenntnisse in Wort und Schrift setzen wir voraus.")[0] == "C1"
    assert level("Du kommunizierst sicher in deutscher und englischer Sprache.")[0] == "C1"
    assert level("Confident German communication skills are required.")[0] == "C1"
    assert level("Sicherer Umgang mit SQL; Deutschkenntnisse sind von Vorteil.")[0] == ""     # 'sicher' about SQL
    assert level("Sicherer Umgang mit Python und gute Deutschkenntnisse.")[0] == "B2"


# ---- 24 Dec 2026: 'Data Analyst – Hyra' and 'Quereinsteiger Data Scientist' are courses paid by a Bildungsgutschein
COURSE_EN = ("A growing education and professional development business is looking for motivated individuals to join a "
             "certified training and career transition programme. Interest in business processes. Currently seeking new "
             "employment or looking for a career change with eligibility for educational funding. German at a B2 level to "
             "ensure success in the training modules. Fully funded training through government educational vouchers. 1:1 "
             "coaching, application document reviews, and interview preparation.")
COURSE_DE = ("Quereinstieg als Data Analyst: Weiterbildung mit Zertifikat, 100 % gefördert durch den Bildungsgutschein der "
             "Agentur für Arbeit. Keine Vorkenntnisse nötig. Nach dem Kurs unterstützen wir dich mit Bewerbungscoaching.")
REAL_JOBS = ["Data Analyst (m/w/d) bei einem Bildungsträger: Du baust Dashboards für unser Kursgeschäft und wertest aus, wie "
             "viele Teilnehmer mit Bildungsgutschein starten. SQL, Power BI, 2 Jahre Erfahrung, unbefristeter Vertrag.",
             "Trainee program: 18 months with training modules, mentoring, coaching and a permanent contract. SQL and Python.",
             "We welcome career changers. No previous experience required. You get training on the job and a buddy."]


def test_a_paid_course_is_not_a_job():
    from jobhunter.filters import is_course
    assert is_course(COURSE_EN) and is_course(COURSE_DE)
    assert not any(is_course(t) for t in REAL_JOBS) and not is_course("")


def test_a_course_is_dropped_with_a_clear_reason():
    from jobhunter.filters import evaluate
    from jobhunter.models import Job
    j = Job("email", "1", "Hyra", "Data Analyst", "https://x.y/1", location="Germany", description=COURSE_EN)
    assert evaluate(j, {"title_keywords": ["data analyst"], "anywhere_in_germany": True, "german_level": "B2"}
                    ).excluded_reason == "not a job: a training course (paid by a Bildungsgutschein)"


def test_real_jobs_at_training_companies_are_kept():
    from jobhunter.filters import is_course
    for t in ("Data Analytics Trainer (m/w/d), Festanstellung, 48.000 € Gehalt. Quereinsteiger willkommen. Du unterrichtest "
              "Teilnehmer mit Bildungsgutschein nach unserem Curriculum in der Weiterbildung.",
              "BI Analyst at an EdTech company, permanent contract. Our certified training for career changers is paid by a "
              "Bildungsgutschein; you analyse how participants finish the curriculum."):
        assert not is_course(t)
