import base64
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT))


class FakeResponse:
    def __init__(self, status=200, text="", data=None):
        self.status_code = status
        self.text = text if data is None else json.dumps(data)
        self._data = data
        self.content = self.text.encode("utf-8")

    def json(self):
        return self._data if self._data is not None else json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """Routes the public job-board API URLs to local fixture files."""

    def __init__(self):
        self.calls = []
        self.headers = {}

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        if "greenhouse.io/v1/boards/acme/jobs" in url:
            return FakeResponse(data=json.loads((FIX / "greenhouse.json").read_text()))
        if "lever.co/v0/postings/beta" in url:
            return FakeResponse(data=json.loads((FIX / "lever.json").read_text()))
        if "ashbyhq.com/posting-api/job-board/gamma" in url:
            return FakeResponse(data=json.loads((FIX / "ashby.json").read_text()))
        if "zeta.jobs.personio.de/xml" in url:
            return FakeResponse(text=(FIX / "personio.xml").read_text())
        if "arbeitnow.com/api/job-board-api" in url:
            if "page=2" in url:
                return FakeResponse(data={"data": [], "links": {"next": None}})
            return FakeResponse(data=json.loads((FIX / "arbeitnow.json").read_text()))
        if url.endswith("/pc/v6/jobs"):
            return FakeResponse(data=json.loads((FIX / "ba_search.json").read_text()))
        if "/pc/v4/jobdetails/" in url:
            refnr = base64.b64decode(url.rsplit("/", 1)[1]).decode()
            n = "1" if "1111" in refnr else "2"
            return FakeResponse(data=json.loads((FIX / f"ba_detail_{n}.json").read_text()))
        return FakeResponse(status=404)


@pytest.fixture
def session():
    return FakeSession()


@pytest.fixture
def config():
    cfg = yaml.safe_load((ROOT / "config" / "config.example.yaml").read_text())
    cfg["sources"]["companies"] = [
        {"name": "Acme", "ats": "greenhouse", "slug": "acme"},
        {"name": "Beta", "ats": "lever", "slug": "beta"},
        {"name": "Gamma", "ats": "ashby", "slug": "gamma"},
        {"name": "Zeta", "ats": "personio", "slug": "zeta"},
    ]
    cfg["sources"]["arbeitsagentur"]["queries"] = ["Data Engineer"]
    cfg["sources"]["arbeitsagentur"]["include_remote"] = False
    cfg["tailoring"]["make_pdf"] = False
    cfg["search"]["from_profile"] = False         # these tests check the hand-written example search
    return cfg


@pytest.fixture
def profile():
    return yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())


@pytest.fixture
def settings(config, profile, tmp_path, monkeypatch):
    from jobhunter import config as cfgmod
    from jobhunter import pipeline
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'jobs.db'}")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(pipeline, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    return cfgmod.Settings(config=config, profile=profile)


@pytest.fixture(autouse=True)
def _own_hidden_companies(tmp_path, monkeypatch):
    """Tests never read or write your real list of hidden companies."""
    from jobhunter import hidden
    monkeypatch.setattr(hidden, "FILE", tmp_path / "hidden-companies.json")


@pytest.fixture(autouse=True)
def _own_employer_list(tmp_path, monkeypatch):
    """Tests never read or write your real list of IT employers."""
    from jobhunter import employers
    monkeypatch.setattr(employers, "FILE", tmp_path / "employers.json")


@pytest.fixture(autouse=True)
def _own_run_status(tmp_path, monkeypatch):
    from jobhunter import runstatus
    monkeypatch.setattr(runstatus, "FILE", tmp_path / "last-run.json")


@pytest.fixture(autouse=True)
def _own_ai_checks(tmp_path, monkeypatch):
    from jobhunter import aicheck
    monkeypatch.setattr(aicheck, "FOLDER", tmp_path / "ai-checks")


@pytest.fixture(autouse=True)
def _own_big_company_list(tmp_path, monkeypatch):
    """Tests never test real careers sites and never touch data/big-companies.json."""
    from jobhunter import bigcompanies
    monkeypatch.setattr(bigcompanies, "FILE", tmp_path / "big-companies.json")
    monkeypatch.setattr(bigcompanies, "CHECK_PER_RUN", 0)


@pytest.fixture(autouse=True)
def _no_workday_pause(monkeypatch):
    from jobhunter.collectors import ats
    monkeypatch.setattr(ats, "WORKDAY_PAUSE", 0)


@pytest.fixture(autouse=True)
def _own_ai_status(tmp_path, monkeypatch):
    from jobhunter import llm
    monkeypatch.setattr(llm, "STATUS_FILE", tmp_path / "ai-status.json")


@pytest.fixture(autouse=True)
def _no_problem_emails(tmp_path, monkeypatch):
    """Tests never send real emails."""
    from jobhunter import alerts
    monkeypatch.setattr(alerts, "FILE", tmp_path / "alerts-sent.json")
    monkeypatch.setattr("jobhunter.notify.send_email", lambda *a, **k: False)


@pytest.fixture(autouse=True)
def _no_real_feeds_or_watched_companies(tmp_path, monkeypatch):
    """Tests never read the real job feeds or look up the watched companies (tests of them switch back on)."""
    from jobhunter.collectors import feeds
    from jobhunter import targets
    monkeypatch.setattr(feeds, "STATE_FILE", tmp_path / "feeds-state.json")
    monkeypatch.setattr(feeds, "FEEDS", {})
    monkeypatch.setattr(targets, "PER_RUN", 0)
