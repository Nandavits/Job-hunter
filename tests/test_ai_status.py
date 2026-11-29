import pytest

from jobhunter import llm


class APIError(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.status_code = code


class Inner:
    def __init__(self, error=None):
        self.error = error

    def create(self, **kw):
        if self.error:
            raise self.error
        return "reply"


def client(error=None):
    class C:
        messages = Inner(error)
    return llm._Client(C(), openrouter=True)


def test_no_credit_shows_a_warning_until_the_ai_works_again():
    with pytest.raises(APIError):
        client(APIError("Insufficient credits. Add more using https://openrouter.ai/settings/credits", 402)) \
            .messages.create(model="claude-sonnet-5-5")
    assert "no credit left" in llm.warning()
    assert client().messages.create(model="claude-sonnet-5-5") == "reply"
    assert llm.warning() == ""


def test_anthropic_low_balance_and_bad_key_are_recognised():
    assert llm.problem_of(APIError("Your credit balance is too low to access the Anthropic API.", 400)) == "credits"
    assert llm.problem_of(APIError("invalid x-api-key", 401)) == "key"
    assert llm.problem_of(APIError("Overloaded", 529)) == ""          # a short outage is not a warning
    with pytest.raises(APIError):
        client(APIError("invalid x-api-key", 401)).messages.create(model="m")
    assert "not accepted" in llm.warning()


def test_dashboard_shows_the_warning(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jobhunter.dashboard import create_app
    from jobhunter.storage import Store
    llm.record("credits", "Insufficient credits")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'j.db'}")
    page = TestClient(create_app(store=Store(f"sqlite:///{tmp_path / 'j.db'}"))).get("/").text
    assert "no credit left" in page


def test_jobs_in_india_get_the_salary_in_indian_terms():
    from jobhunter.autofill import local_answers
    profile = {"answers": {"salary_expectation": "55,000 - 60,000 EUR per year",
                           "salary_expectation_india": "16 - 20 LPA"}}
    values = {"salary_expectation": "55,000 - 60,000 EUR per year"}
    assert local_answers(values, {"location": "Bengaluru, Karnataka, India"}, profile)["salary_expectation"] \
        == "16 - 20 LPA"
    assert local_answers(values, {"location": "Berlin, Germany"}, profile)["salary_expectation"] \
        == "55,000 - 60,000 EUR per year"


def test_more_ai_typical_phrases_are_caught():
    from jobhunter.style import problems
    text = ("Furthermore, I have honed my skills. It is a testament to my work. "
            "In today's world I not only build pipelines but also dashboards.")
    found = problems(text)
    assert {"furthermore", "honed", "testament to", "in today's"} <= set(found)
    assert any(f.startswith("not only") for f in found)
    assert problems("I built dbt models on PostgreSQL for the sales team.") == []
