from types import SimpleNamespace as NS

import pytest

from jobhunter import agent


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    from jobhunter import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)


JOB = {"uid": "u1", "company": "Acme Data", "title": "Data Analyst", "location": "Berlin",
       "apply_url": "https://acme.example/jobs/1", "description": "We analyse logistics data with SQL."}


class FakeAI:
    """Plays the agent: opens two pages, then saves a brief (one point with a made-up source)."""
    def __init__(self):
        self.turn, self.seen = 0, []

    def create(self, **kw):
        self.turn += 1
        self.seen.append(kw["messages"][-1])
        if self.turn == 1:
            return NS(stop_reason="tool_use", content=[
                NS(type="text", text="I will open the ad and the about page."),
                NS(type="tool_use", id="a", name="fetch_page", input={"url": "https://acme.example/jobs/1"}),
                NS(type="tool_use", id="b", name="fetch_page", input={"url": "https://acme.example/about"})])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="c", name="save_research", input={
            "company_summary": "Acme Data builds route-planning software for 400 logistics firms.",
            "role_context": "The analyst supports the pricing team.",
            "talking_points": [
                {"point": "Launched a CO2 dashboard in 2026", "source": "https://acme.example/about"},
                {"point": "Raised 1 billion", "source": "https://made-up.example/news"}],
            "interview_questions": ["How would you measure delivery delays?"],
            "watch_out": []})])


def test_agent_decides_what_to_read_and_keeps_only_verified_facts():
    ai = FakeAI()
    pages = {"https://acme.example/jobs/1": "PAGE ad text", "https://acme.example/about": "PAGE about: CO2 dashboard"}
    brief = agent.research(JOB, client=NS(messages=ai), fetch=lambda url: pages.get(url, "ERROR"))
    assert brief["pages_opened"] == list(pages)
    assert [p["point"] for p in brief["talking_points"]] == ["Launched a CO2 dashboard in 2026"]  # made-up dropped
    assert agent.load("u1")["company_summary"].startswith("Acme Data")
    # the page text went back to the AI as tool results
    assert any(isinstance(m["content"], list) and m["content"][0].get("type") == "tool_result" for m in ai.seen)
    block = agent.for_prompt(JOB)
    assert "CO2 dashboard" in block and "made-up" not in block and "nothing else about the company" in block


@pytest.mark.parametrize("url", ["http://127.0.0.1:8095/", "http://localhost/", "http://192.168.0.1/", "file:///C:/x",
                                 "https://www.linkedin.com/company/acme"])
def test_agent_never_opens_your_laptop_local_network_or_social_sites(url):
    assert agent.fetch_page(url).startswith("ERROR")


def test_research_is_used_in_the_cover_letter_prompt(profile):
    from jobhunter.tailor import tailor
    agent._save(JOB, {"company_summary": "Acme Data builds route-planning software.",
                      "talking_points": [{"point": "CO2 dashboard", "source": "https://acme.example/about"}],
                      "interview_questions": []}, ["https://acme.example/about"])
    sent = []
    payload = {"title": "Data Analyst", "summary": "x", "bullet_order": [], "skills_order": [],
               "cover_letter": ["a " * 60] * 4, "fit_notes": [], "gaps": [], "requirements": [], "interview_tips": []}

    def create(**kw):
        sent.append(kw["messages"][0]["content"])
        return NS(content=[NS(type="tool_use", id="1", input=payload)])
    tailor(profile, {**JOB, "description": JOB["description"] * 10}, client=NS(messages=NS(create=create)))
    assert "COMPANY RESEARCH" in sent[0] and "CO2 dashboard" in sent[0]
