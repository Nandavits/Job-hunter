import datetime as dt

from jobhunter.collectors import englishjobs
from jobhunter.filters import evaluate as apply_filters

PAGE = b"""<html><body><div id="results">
<div id="f9e34b29948bb989" class="job js-job"><div class="p-3">
<a href="/clickout/f9e34b29948bb989" class="js-joblink"><svg></svg><h3 itemprop="title"><em>Data</em> <em>Analyst</em> (m/f/d)</h3></a>
<div class="flex"><div class="flex-1"><ul><li><svg></svg> KWS Group</li><li><svg></svg> Einbeck</li><li><svg></svg> November 27</li></ul></div></div>
<div class="text-sm"><p>We are looking for a Data Analyst (m/f/d) to help integrate and transform breeding data ...</p></div>
</div></div></div></body></html>"""


def test_result_page_is_read():
    jobs = englishjobs.parse(PAGE, today=dt.date(2026, 11, 29))
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.company, j.title, j.location, j.posted_at) == ("KWS Group", "Data Analyst (m/f/d)", "Einbeck, Germany",
                                                              "2026-11-27")
    assert j.url == "https://englishjobs.de/clickout/f9e34b29948bb989"
    assert j.description == "" and "breeding data" in j.extra["summary"]


def test_dates():
    today = dt.date(2026, 1, 5)
    assert englishjobs._date("December 30", today) == "2025-12-30"      # not in the future
    assert englishjobs._date("yesterday", today) == "2026-01-04"
    assert englishjobs._date("3 days ago", today) == "2026-01-02"


def test_short_ads_are_not_dropped_for_missing_ad_text():
    job = englishjobs.parse(PAGE, today=dt.date.today())[0]
    job.posted_at = dt.date.today().isoformat()
    cfg = {"title_keywords": ["data analyst"], "skip_jobs_without_ad_text": True, "anywhere_in_germany": True,
           "locations": ["germany"], "min_score": 70}
    assert apply_filters(job, cfg).excluded_reason == ""


def test_englishjobs_links_are_not_opened_automatically():
    from jobhunter.collectors import description_for

    class S:
        opened = []

        def get(self, url, **kw):
            S.opened.append(url)
            raise RuntimeError("no network in tests")
    assert description_for(S(), "https://englishjobs.de/clickout/abc") == ""
    assert S.opened == []
    try:
        description_for(S(), "https://englishjobs.de/clickout/abc", by_you=True)
    except Exception:
        pass
    assert S.opened                              # you asked: it is opened


BADGE_PAGE = b"""<div class="job js-job" id="0fc34f926efd8cc0"><div class="p-3">
<a href="/clickout/0fc34f926efd8cc0" class="js-joblink"><h3>Trainee - Central IT (m/f/d)</h3></a>
<ul><li>Apply now!</li><li>DDV Mediengruppe</li><li>Verl</li><li>October 26</li></ul></div></div>"""


def test_badges_are_not_read_as_company():
    job = englishjobs.parse(BADGE_PAGE, today=dt.date(2026, 11, 29))[0]
    assert (job.company, job.location, job.posted_at) == ("DDV Mediengruppe", "Verl, Germany", "2026-10-26")


def test_a_badge_company_counts_as_the_same_job():
    from jobhunter.dedupe import same_job
    assert same_job("Apply now!", "Trainee - Central IT (m/f/d)", "DDV Mediengruppe", "Trainee - Central IT (m/f/d)")
