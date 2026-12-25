"""Cover letters must not argue against the candidate. The sentences are from real letters (Dec 2026)."""
import pytest

from jobhunter.letter import sentences, strip_weak, weak_sentences, weakness

LACKS = ["My main gap is banking: I have not worked in finance.",
         "I have no examples of AI-powered agents to show.",
         "I haven't deployed a machine learning model to production yet, and I haven't worked in pharma.",
         "I also have no LLM automation work to point to yet.",
         "Fraud data in payments is new to me.",
         "Databricks is the one part that's new to me.",
         "My analyst experience is also shorter than the 2 to 5 years in the ad.",
         "My production work so far is on the data engineering side, not on deploying ML models.",
         "I should be clear about the gap.",
         "Business Cases habe ich bisher nicht als eigene Aufgabe erstellt.",
         "Eine Lücke gibt es."]
MACHINE = ["The ad text I saw was cut off, so I cannot say which tools you use.",
           "The ad is short, so I based this letter on the job title.",
           "The ad gives few details, so I am going by the job title.",
           "Your Data Scientist role at Hays showed up in my job alert.",
           "This is based on your alert for “Junior Data Analyst”.",
           "I am based in Berlin now, and my profile says I can relocate within Germany.",
           "<rewrite> The Data Analyst role at Airbus interests me."]
PLACE = ["The role is in Chennai, so I would like to talk about location as well.",
         "I would like to talk about whether remote work is possible."]
GOOD = ["By profiling pipeline coverage in SQL, I found a data gap across 14 consecutive quarters.",
        "In another case, revenue was overstated because a payer-type dimension was not filtered.",
        "I like that your ad asks for ownership in production, not only for models on paper.",
        "I learned medical fee accounting on the job, so a new subject area is not new to me.",
        "I have used Google Cloud and Kafka, so a cloud data platform isn't new to me.",
        "I check every dataset against official statements, so errors do not reach the dashboard.",
        "I work with PostgreSQL, comparable to Snowflake.",
        "I have not only built the charts but also the tests behind them.",
        "I finish my M.Sc. Data Science in December 2026.",
        "Ich habe nicht nur die Dashboards gebaut, sondern auch die Tests.",
        "Ich baue dbt-Modelle auf PostgreSQL und prüfe Zahlen gegen die Quelle.",
        "I am based in Berlin and work in English."]


@pytest.mark.parametrize("s", LACKS + MACHINE + PLACE)
def test_sentences_that_work_against_you_are_found(s):
    assert weakness(s), s


@pytest.mark.parametrize("s", GOOD)
def test_normal_sentences_are_left_alone(s):
    assert weakness(s) == "", s


def test_the_german_level_only_counts_when_the_ad_does_not_ask_for_german():
    s = "My German is A2 and I am still learning it."
    assert "German" in weakness(s)
    assert weakness(s, german_asked=True) == ""


def test_abbreviations_do_not_cut_a_sentence():
    assert sentences("I finish my M.Sc. Data Science at IU. At Miller GmbH & Co. KG I work on data.") == \
        ["I finish my M.Sc. Data Science at IU.", "At Miller GmbH & Co. KG I work on data."]


def test_strip_weak_takes_out_only_the_weak_sentences():
    letter = ["I build dbt models. The ad text I saw was cut off, so I cannot say which tools you use.",
              "My main gap is banking.", "I am based in Berlin."]
    assert strip_weak(letter) == ["I build dbt models.", "I am based in Berlin."]
    assert [w for w, _ in weak_sentences(strip_weak(letter))] == []
    assert strip_weak(["I use dbt. I know Spark well."], also=lambda s: "Spark" in s) == ["I use dbt."]


# ---- the AI's letter: written again, and in the end only the weak sentence is taken out
def _payload(p2, summary="Data engineer: dbt, Python and PostgreSQL.", **extra):
    long = "I build dbt models on PostgreSQL and check every number against its source before anybody uses it. "
    return {"title": "Data Engineer", "summary": summary, "bullet_order": [], "skills_order": [],
            "cover_letter": [long * 4, p2, long * 2, "I live in Berlin, work in English and would like to talk."],
            "fit_notes": [], "gaps": ["Spark"], "interview_tips": [], **extra}


JOB = {"title": "Data Engineer", "company": "Acme", "location": "Berlin",
       "description": "You build pipelines with dbt and Python on PostgreSQL. " * 6}
WEAK = "I run Airflow every day. My main gap is Spark, and the ad text I saw was cut off."


def test_a_letter_that_argues_against_you_is_written_again():
    from jobhunter.tailor import tailor
    from test_similar import SeqClient, profile
    client = SeqClient([_payload(WEAK), _payload("I run Airflow every day and keep the code in Git.")])
    t = tailor(profile(), JOB, client=client)
    assert client.calls == 2
    assert weak_sentences(t.letter_paragraphs) == [] and "keep the code in Git" in " ".join(t.letter_paragraphs)


def test_in_the_end_only_the_weak_sentence_goes_and_the_tailored_cv_stays():
    from jobhunter.tailor import tailor
    from test_similar import SeqClient, profile
    t = tailor(profile(), JOB, client=SeqClient([_payload(WEAK)] * 3))
    text = " ".join(t.letter_paragraphs)
    assert "I run Airflow every day." in text and "gap" not in text and "cut off" not in text
    assert t.summary == "Data engineer: dbt, Python and PostgreSQL." and t.engine == "claude" and not t.note


def test_a_claimed_tool_in_the_letter_does_not_cost_the_tailored_cv():
    """24 Dec 2026: 5 sent applications had the standard CV because one letter sentence named SAP or Azure."""
    from jobhunter.tailor import tailor
    from test_similar import SeqClient, profile
    t = tailor(profile(), JOB, client=SeqClient([_payload("I run Airflow every day. I know Databricks well.")] * 3))
    text = " ".join(t.letter_paragraphs)
    assert "Databricks" not in text and "I run Airflow every day." in text
    assert t.summary == "Data engineer: dbt, Python and PostgreSQL."


def test_the_keyword_line_counts_your_skills_when_the_ai_sent_no_list():
    from jobhunter.tailor import tailor
    from test_similar import SeqClient, profile
    t = tailor(profile(), JOB, client=SeqClient([_payload("I run Airflow every day.")]))
    assert not t.keyword_report.startswith("Ad keywords: 0 you have"), t.keyword_report
    assert "missing" not in t.keyword_report                       # not known, so not said


def test_the_template_letter_lists_no_gaps():
    from jobhunter.tailor import fallback
    from test_similar import profile
    job = {**JOB, "description": "Snowflake, Spark, Kafka and dbt. " * 8}
    text = " ".join(fallback(profile(), job).letter_paragraphs)
    assert weak_sentences(fallback(profile(), job).letter_paragraphs) == [] and "Spark" not in text


# ---- who the letter is addressed to
def test_the_greeting_never_uses_the_job_title_as_the_company():
    from jobhunter.multiuser.tailoring import clean_job
    a = clean_job({"title": "Hays is hiring for a Data Scientist role. This is based on your alert for “ML Engineer”.",
                   "company": "Data Scientist (Hays)", "location": "Hamburg", "url": "https://www.linkedin.com/jobs/view/1"})
    assert (a["title"], a["company"]) == ("Data Scientist", "Hays")
    b = clean_job({"title": "Data Analyst (w/m/d)", "company": "Fielmann AG - Hamburg",
                   "location": "Als Data Analyst (w/m/d) übersetzt du komplexe Daten in klare Insights und unterstützt die Bereiche",
                   "url": "https://de.indeed.com/viewjob?jk=1"})
    assert (b["company"], b["location"]) == ("Fielmann AG", "Hamburg")
    c = clean_job({"title": "Data Analyst", "company": "Researchinn Investm...", "location": "Pune", "url": "https://x.y/1"})
    assert c["company"] == ""                                      # cut off: no name is better than half a name
    d = clean_job({"title": "Junior Data Engineer", "company": "at Reply Deutschland SE in", "location": "Berlin", "url": ""})
    assert d["company"] == "Reply Deutschland SE"
    e = clean_job({"title": "Data Analyst", "company": "Data Analyst", "location": "", "url": ""})
    assert e["company"] == ""
    same = {"title": "Data Analyst", "company": "Bosch - Rexroth", "location": "Ulm", "url": "https://bosch.com/1", "uid": "u"}
    assert clean_job(same) == same                                 # a normal job is not touched


def test_a_letter_without_a_company_name(tmp_path):
    from docx import Document
    from jobhunter.documents import build_letter
    from jobhunter.tailor import Tailoring
    from test_similar import profile
    p = profile()
    p.setdefault("personal", {"first_name": "Jane", "last_name": "Doe", "city": "Berlin", "country": "Germany"})
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=[], letter_paragraphs=["Hello there."])
    build_letter(p, t, {"title": "Data Analyst", "company": "", "location": ""}, tmp_path / "l.docx")
    lines = [x.text for x in Document(tmp_path / "l.docx").paragraphs]
    assert "Dear Hiring Team," in lines and not any("Hiring Team Hiring Team" in l or "Team – " in l for l in lines)


# ---- sentences of an independent review (24 Dec 2026): the first version flagged 34 of 42 good ones
REVIEW_GOOD = ['When a pipeline fails, an alert goes to Slack and I fix it before the business day starts.',
 'I set up monitoring in Airflow so the alert reaches the right person within minutes.',
 'I built data quality tests in dbt so that gaps are found before the dashboard is refreshed.',
 'I found the main gap in our sales funnel and the team fixed it within two weeks.',
 'I speak daily with remote teams in India and Germany.',
 'I talk to stakeholders in every location to understand their numbers.',
 'I discuss requirements with remote colleagues every week.',
 'My query now runs in less than the 10 minutes it took before.',
 'I do not stop at the dashboard: I check whether people use it.',
 'I never publish a number that I have not checked against its source.',
 'My pipelines process 2 million rows a day, not counting the nightly backfills.',
 'My work reduced reporting time by 40%, not by adding people but by automating.',
 "I don't wait for tickets; I look at the logs first.",
 'I cannot imagine a better place to use my dbt skills.',
 'My closest work partners are finance controllers.',
 'I wrote the job description parser that ends manual tagging.',
 'I maintain product listing data and cut errors by 30%.',
 'I reduced the listing load time and made the description field short and consistent.',
 'I cleaned up 4,000 product descriptions, and the listing has only valid entries now.',
 'I am improving the way German customer data is matched.',
 'I load data from the German B2B shop into BigQuery.',
 'I translate basic German reports into English dashboards.',
 'I built a classifier for A1 and A2 paper formats for a German printer.',
 'Ich habe die Berichte automatisiert, sodass keine manuellen Schritte mehr nötig sind.',
 'Ich habe Datenqualitätstests eingeführt, damit fehlerhafte Zahlen nicht in Dashboards landen.',
 'Ich arbeite strukturiert und verliere auch bei vielen Anfragen nicht den Überblick.',
 'Im Monitoring sehe ich Lücken sofort, denn Lücken sind im Dashboard rot markiert.',
 'Dabei habe ich gelernt, dass gute Zahlen nichts wert sind, wenn sie niemand versteht.',
 'Mit dbt habe ich 40 Modelle gebaut, die es bisher nicht gab.',
 'Bisher nicht genutzte Datenquellen habe ich in BigQuery zusammengeführt.',
 'Über den Standort Berlin hinaus betreue ich Teams in Indien.',
 'In my current role I own 30 Airflow DAGs and 120 dbt models.',
 'I would like to discuss how my work with dbt fits your remote team.',
 'I am based in Berlin and I would be glad to talk about the role in an interview, on site or remote.',
 'I would like to talk about the role; I can work from your Hamburg location.',
 'I ask questions early so the team does not build the wrong report.',
 'My work at Tangent covers the full path from raw data to dashboard, not only the SQL part.',
 'My experience covers modelling, testing and reporting, not just queries.',
 'I check data every morning, so problems never reach the board, and I have no backlog.',
 'I am responsible for the pipelines and the alerts.',
 'The dashboard shows gaps are closing.',
 'My daily work is with dbt, not Excel.',
 'Ich kann Ergebnisse so erklären, dass keine Fragen offen bleiben.',
 'I cannot wait to join.',
 'I have never missed a reporting deadline.',
 'I do not need sponsorship to work in Germany.',
 'I analyse location data for the sales team.']
REVIEW_BAD = ['Although I have not used Kafka, I know streaming.',
 'Although I lack Spark experience, I learn fast.',
 'I am new to Snowflake.',
 'I have less than five years of experience.',
 'I have little experience with Tableau.',
 'I have never used Spark.',
 'I have only basic knowledge of Power BI.',
 'I have yet to work with Azure.',
 "I haven't used Spark.",
 'I speak German at A2.',
 'I would need to relocate to Munich.',
 "I've not used Spark.",
 'Ich habe zwar keine Erfahrung mit Snowflake, aber mit BigQuery.',
 'Kafka is something I still need to learn.',
 'Meine Deutschkenntnisse sind noch ausbaufähig.',
 'Mit Azure habe ich nur wenig Erfahrung.',
 'Mit Snowflake habe ich noch keine Erfahrung.',
 'My German is at A2 level.',
 'My experience with AWS is limited.',
 "Snowflake is a tool I haven't worked with.",
 'Snowflake ist neu für mich.',
 'Snowflake kenne ich nicht.',
 'Snowflake müsste ich noch lernen.',
 'Spark would be a new tool for me.',
 "While I haven't used Snowflake, I know BigQuery well."]


@pytest.mark.parametrize("s", REVIEW_GOOD)
def test_good_sentences_of_the_review_stay(s):
    assert weakness(s) == "", weakness(s)


@pytest.mark.parametrize("s", REVIEW_BAD)
def test_weak_sentences_of_the_review_are_found(s):
    assert weakness(s)


def test_nothing_false_or_broken_is_left_after_taking_a_sentence_out():
    assert strip_weak(["I have not used Spark. That said, I know its concepts well. However, dbt is my daily tool. I test it."]) == \
        ["I test it."]
    assert strip_weak(["Ich habe Werkzeuge wie z. B. Airflow noch nicht benutzt. Ich baue Modelle."]) == ["Ich baue Modelle."]
    assert strip_weak(["I would enjoy working with Kafka. It is new to me. I run streaming jobs in Airflow."]) == \
        ["I would enjoy working with Kafka. I run streaming jobs in Airflow."]


SOMETIMES = ["Kubernetes", "Google Cloud", "Kafka"]


@pytest.mark.parametrize("text,right", [
    ("Works in SQL and dbt, with Kubernetes, Google Cloud (GCP) and Apache Kafka in daily use. Builds dashboards.",
     "Works in SQL and dbt, with Kubernetes, Google Cloud (GCP) and Apache Kafka. Builds dashboards."),
    ("I use Kafka every day.", "I use Kafka."),
    ("I work daily with Kubernetes and SQL.", "I work with Kubernetes and SQL."),
    ("My daily work includes Google Cloud.", "My work includes Google Cloud."),
    ("Ich arbeite täglich mit Kubernetes.", "Ich arbeite mit Kubernetes."),
    ("I write SQL every day. I review pipelines on Kubernetes.", "I write SQL every day. I review pipelines on Kubernetes."),
    ("I forecast daily sales and stream them with Kafka.", "I forecast daily sales and stream them with Kafka."),
    ("I work in English every day.", "I work in English every day.")])
def test_a_tool_used_sometimes_is_never_in_daily_use(text, right):
    from jobhunter.letter import no_daily_claims
    assert no_daily_claims(text, SOMETIMES) == right
    assert no_daily_claims(text, []) == text


def test_the_tailored_texts_respect_used_sometimes():
    from types import SimpleNamespace
    from jobhunter.letter import calm_frequency
    t = SimpleNamespace(summary="Kafka in daily use.", letter_paragraphs=["I use Kafka every day.", "Hi."],
                        rewrites={"bullet.0.0": "Run Kafka every day"})
    calm_frequency(t, {"used_sometimes": ["Kafka"]})
    assert (t.summary, t.letter_paragraphs, t.rewrites) == ("Kafka.", ["I use Kafka.", "Hi."], {"bullet.0.0": "Run Kafka"})
    calm_frequency(t, {})                                   # nobody has to fill this in
