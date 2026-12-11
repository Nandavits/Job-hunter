"""The free job feeds and the Workable reader (sample data shaped like the real answers, checked Dec 2026)."""
import time

from jobhunter.collectors import ats, feeds

BSJ = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Berlin Startup Jobs</title>
<item><title>Junior Data Analyst (m/f/d) // Acme Labs</title>
<link>https://berlinstartupjobs.com/engineering/junior-data-analyst-acme-labs/</link>
<pubDate>Thu, 10 Dec 2026 12:51:58 +0000</pubDate><description><![CDATA[<p>We look for a data analyst.</p>]]></description></item>
<item><title>Head of Growth // Beta &amp; Co</title><link>https://berlinstartupjobs.com/other/head-of-growth-beta/</link>
<pubDate>Wed, 09 Dec 2026 08:00:00 +0000</pubDate><description>x</description></item></channel></rss>"""


def test_berlin_startup_jobs_feed():
    jobs = feeds.parse_bsj(BSJ)
    assert [(j.title, j.company) for j in jobs] == [("Junior Data Analyst (m/f/d)", "Acme Labs"), ("Head of Growth", "Beta & Co")]
    assert jobs[0].posted_at.startswith("2026-12-10T12:51") and jobs[0].location == "Berlin, Germany"
    assert jobs[0].url.startswith("https://berlinstartupjobs.com/") and jobs[0].extra["short_ad"]


def test_jobicy_himalayas_remoteok_workingnomads_hn():
    j = feeds.parse_jobicy({"jobs": [{"id": 1, "url": "https://jobicy.com/jobs/1-x", "jobTitle": "Data Analyst",
                                      "companyName": "A", "jobGeo": "Germany", "pubDate": "2026-12-11T03:23:07+00:00",
                                      "jobDescription": "<p>SQL</p>"}]})
    assert j[0].title == "Data Analyst" and j[0].location == "Remote (Germany)" and j[0].posted_at.startswith("2026-12-11")
    h = feeds.parse_himalayas({"jobs": [{"title": "BI Analyst", "companyName": "B", "pubDate": 1796880633,
                                         "guid": "https://himalayas.app/companies/b/jobs/bi-analyst"}]}, "Germany")
    assert h[0].url.endswith("bi-analyst") and h[0].posted_at.startswith("2026")
    r = feeds.parse_remoteok([{"legal": "notice"},
                              {"id": "9", "position": "Data Engineer", "company": "C", "url": "https://remoteok.com/x",
                               "date": "2026-12-09T18:40:16+00:00", "tags": ["data"], "location": "Europe"},
                              {"id": "8", "position": "Sales Rep", "company": "D", "url": "https://remoteok.com/y",
                               "tags": ["sales"]}])
    assert [x.title for x in r] == ["Data Engineer"]                 # notice and non-data roles left out
    w = feeds.parse_workingnomads([{"url": "https://www.workingnomads.com/job/go/1/", "title": "Data Analyst",
                                    "company_name": "E", "category_name": "Data", "pub_date": "2026-12-10T08:12:10-05:00"}])
    assert w[0].external_id == "1" and w[0].posted_at.startswith("2026-12-10T13:12")
    hn = feeds.parse_hn([{"objectID": "42", "created_at": "2026-12-01T16:00:00Z",
                          "comment_text": "Acme | Junior Data Analyst | Berlin, Germany | Onsite<p>We use SQL and dbt."},
                         {"objectID": "43", "comment_text": "Other | Data Scientist | San Francisco | Onsite"}])
    assert [(x.company, x.title, x.location) for x in hn] == [("Acme", "Junior Data Analyst", "Berlin, Germany")]


def test_workable_reader():
    data = {"name": "Hugging Face", "jobs": [{"title": "ML Engineer", "shortcode": "81B46579FE", "city": "Paris",
                                              "country": "France", "url": "https://apply.workable.com/j/81B46579FE",
                                              "published_on": "2026-05-29", "telecommuting": True,
                                              "locations": [{"city": "Berlin", "country": "Germany"}]}]}
    jobs = ats.parse_workable(data, "Hugging Face")
    assert jobs[0].location == "Berlin, Germany, remote" and jobs[0].posted_at == "2026-05-29"
    assert [m for p in ats.ATS_PATTERNS for m in [p[0].search("https://apply.workable.com/huggingface/")] if m]


def test_feeds_are_polite_and_one_failure_does_not_stop_others(tmp_path, monkeypatch):
    calls = []

    def broken(s, q):
        raise RuntimeError("site down")
    monkeypatch.setattr(feeds, "FEEDS", {"a": (lambda s, q: calls.append("a") or [], 2), "b": (broken, 2),
                                         "c": (lambda s, q: calls.append("c") or [], 2)})
    feeds.fetch_all(object(), {}, ["data"])
    assert calls == ["a", "c"] and "site down" in feeds.status()["b"]["error"]
    feeds.fetch_all(object(), {}, ["data"])
    assert calls == ["a", "c"]                                   # not again within 2 hours
    state = feeds.status()
    state["a"]["at"] = time.time() - 3 * 3600
    feeds._save_state(state)
    feeds.fetch_all(object(), {"c": {"enabled": False}}, ["data"])
    assert calls == ["a", "c", "a"]                              # due again; switched-off feeds are skipped


def test_more_alert_senders_are_read():
    from jobhunter.collectors import email_alerts as ea
    for sender, site in (("emails@efinancialcareers.com", "efinancialcareers"), ("bewerber@jobruf.de", "jobruf"),
                         ("westpharma-jobnotification@noreply12.jobs2web.com", "company-alert"),
                         ("kalorimeta-jobs@m.personio.de", "company-alert")):
        assert ea.board_for_sender(sender) == site and any(k in sender for k in ea.KNOWN_SENDERS)
    html = ('<table><tr><td><a href="https://careers.example.com/job/Berlin-Data-Analyst/123">Data Analyst (m/w/d)</a>'
            '<br>Example GmbH<br>Berlin</td></tr></table>')
    jobs = ea.parse_board_html(html, "company-alert")
    assert jobs and jobs[0].title.startswith("Data Analyst")


def test_adzuna_and_jooble_readers():
    from jobhunter.collectors import keyed
    a = keyed.parse_adzuna({"results": [{"id": "5", "title": "<strong>Data</strong> Analyst", "redirect_url": "https://www.adzuna.de/land/ad/5",
                                         "company": {"display_name": "Acme"}, "location": {"display_name": "Berlin"},
                                         "created": "2026-12-11T08:00:00Z", "description": "SQL"}]})
    assert a[0].title == "Data Analyst" and a[0].company == "Acme" and a[0].posted_at.startswith("2026-12-11")
    j = keyed.parse_jooble({"jobs": [{"id": 7, "title": "BI Analyst", "link": "https://jooble.org/desc/7", "company": "B",
                                      "location": "Berlin", "snippet": "Power BI", "updated": "2026-12-10T09:00:00.0000000",
                                      "source": "stepstone.de"}]})
    assert j[0].url.startswith("https://jooble.org") and j[0].posted_at == "2026-12-10T09:00:00"
