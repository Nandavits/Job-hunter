from types import SimpleNamespace

from jobhunter.humanize import humanize, humanize_paragraphs, plain
from jobhunter.style import problems

AI_TEXT = ("I am writing to express my interest in the Data Analyst role. I am passionate about data and eager to "
           "leverage my robust skills. Furthermore, I have honed my SQL — and it is a testament to my work! "
           "In today's fast-paced world, I not only build dashboards but also pipelines.")


def test_rule_based_version_removes_ai_wording_and_keeps_facts():
    out = plain(AI_TEXT)
    assert problems(out) == []
    assert "—" not in out and "!" not in out
    assert "SQL" in out and "Data Analyst" in out
    assert "I'm applying for the Data Analyst role" in out


class FakeClient:
    def __init__(self, reply):
        self.reply, self.sent = reply, []
        self.messages = self

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(text=self.reply)])


def test_ai_rewrite_is_used_and_gets_the_writing_sample():
    client = FakeClient("I'm applying for the Data Analyst role. I like working with data and I use SQL every day.")
    out = humanize(AI_TEXT, {"writing_sample": "Hi Anna, short update from my side."}, client=client)
    assert out.startswith("I'm applying for the Data Analyst role")
    assert "Hi Anna" in client.sent[0]["messages"][0]["content"]


def test_a_rewrite_that_invents_facts_is_not_used():
    client = FakeClient("I'm applying for the Data Analyst role at Google. I led 12 projects with SQL.")
    out = humanize(AI_TEXT, {}, client=client)
    assert "Google" not in out and "12" not in out          # safe rule-based version instead
    assert problems(out) == []


def test_without_a_key_the_rule_based_version_is_used():
    assert humanize(AI_TEXT) == plain(AI_TEXT)


def test_letters_keep_their_paragraphs():
    client = FakeClient("First paragraph about SQL.\n\nSecond paragraph about Python.")
    out = humanize_paragraphs(["First paragraph, leveraging SQL.", "Second paragraph, utilizing Python."], {},
                              client=client)
    assert out == ["First paragraph about SQL.", "Second paragraph about Python."]


def test_dashboard_humanizer_page(tmp_path):
    import re
    from fastapi.testclient import TestClient
    from jobhunter.dashboard import create_app
    from jobhunter.storage import Store
    c = TestClient(create_app(store=Store(f"sqlite:///{tmp_path / 'j.db'}")))
    page = c.get("/humanizer").text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    out = c.post("/humanizer", data={"token": token, "text": AI_TEXT}).text
    assert "Result" in out and "testament" not in out.split("Result", 1)[1]


def test_an_exclamation_mark_inside_a_name_does_not_cut_the_sentence():
    """Telekom's 'Start up! Trainee Program' became 'Start up. Trainee Program' in a letter (24 Dec 2026)."""
    assert plain("The Start up! Trainee Program begins in Bonn.") == "The Start up Trainee Program begins in Bonn."
    assert plain("I like the Start up! community and its events.") == "I like the Start up community and its events."
    assert plain("I would love to talk! My number is above.") == "I would love to talk. My number is above."
