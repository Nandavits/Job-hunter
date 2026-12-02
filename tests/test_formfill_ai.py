import pytest

from jobhunter import config, formfill_ai as F


def test_pick_uses_other_when_the_value_is_not_listed():
    opts = ["Please select", "TU München", "LMU München", "Other"]
    assert F.pick(opts, "LMU München") == "LMU München"
    assert F.pick(opts, "IU International University of Applied Sciences") == "Other"
    assert F.pick(["Yes", "No"], "No") == "No"
    assert F.pick(["Yes", "No"], "Maybe") == ""


def test_answers_are_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    F.ask_later("Name of your high school? *", [], {"company": "Acme", "title": "Analyst"})
    assert [p["question"] for p in F.pending()] == ["Name of your high school?"]
    F.save_answer("Name of your high school?", "Sri Chaitanya Junior College")
    assert F.remembered("name of your HIGH SCHOOL (optional)") == "Sri Chaitanya Junior College"
    assert F.pending() == []


def test_ai_reply_is_parsed():
    assert F._parse('Sure: {"jh1": "No", "jh2": null, "jh3": ""}') == {"jh1": "No", "jh2": None, "jh3": None}
    assert F._parse("no json") == {}


def _chromium():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium(), reason="Playwright Chromium not installed")
def test_every_field_filled_other_for_unknown_college_and_unknown_asked_once(profile, tmp_path, monkeypatch):
    from conftest import FIX
    from jobhunter.autofill import fill
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    sent = []

    def fake_ai(fields, job, profile, extra=None):          # what the model would answer from the profile
        sent.append([f["label"] for f in fields])
        out = {}
        for f in fields:
            low = f["label"].lower()
            if low.startswith("university"):
                out[f["id"]] = "Other"                        # IU is not in the list
            elif "specify your university" in low:
                out[f["id"]] = "IU International University of Applied Sciences"
            elif "visa" in low:
                out[f["id"]] = "No"
            elif "sql" in low:
                out[f["id"]] = "3"
            else:
                out[f["id"]] = None                           # high school: not in the profile
        return out
    monkeypatch.setattr(F, "ai_values", fake_ai)
    asked = []
    seen = {}

    def inspect(page):
        seen.update(page.evaluate("""() => ({uni: document.getElementById('uni').value,
            unio: document.getElementById('unio').value, hs: document.getElementById('hs').value,
            sql: document.getElementById('sql').value, gen: document.getElementById('gen').value,
            visa: (document.querySelector('input[name=visa]:checked') || {}).value,
            consent: document.getElementById('consent').checked})"""))
    job = {"company": "Acme", "title": "Data Analyst", "apply_url": (FIX / "forms" / "ai_fill.html").as_uri()}
    report = fill(job, profile, {}, ["One.", "Two.", "Three.", "Four."], headless=True, inspect=inspect,
                  ask=lambda q, opts: asked.append(q) or "Sri Chaitanya Junior College")
    assert seen["uni"] == "other" and seen["unio"] == "IU International University of Applied Sciences"
    assert seen["visa"] == "n" and seen["sql"] == "3"
    assert seen["hs"] == "Sri Chaitanya Junior College"           # asked, then filled
    assert seen["consent"] is False                                # consent stays yours
    assert seen["gen"] in ("", "Select")                           # never guessed
    assert any("high school" in q.lower() for q in asked)
    assert F.remembered("Name of your high school / secondary school") == "Sri Chaitanya Junior College"

    # next form: the remembered answer is used without asking again
    asked.clear()
    seen.clear()
    fill(job, profile, {}, ["One.", "Two.", "Three.", "Four."], headless=True, inspect=inspect,
         ask=lambda q, opts: asked.append(q) or "")
    assert seen["hs"] == "Sri Chaitanya Junior College" and not any("high school" in q.lower() for q in asked)


def test_sensitive_questions_never_go_to_the_ai(monkeypatch):
    sent = {}

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                sent["text"] = kw["messages"][0]["content"]
                return type("R", (), {"content": [type("B", (), {"text": '{"a": "No"}'})()]})()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr("jobhunter.llm.make_client", lambda key: Client)
    fields = [{"id": "a", "kind": "radio", "label": "Do you need a visa?", "options": ["Yes", "No"]},
              {"id": "b", "kind": "select", "label": "Gender", "options": ["Male", "Female"]},
              {"id": "c", "kind": "select", "label": "Do you have a disability?", "options": ["Yes", "No"]}]
    assert F.ai_values(fields, {"title": "Analyst", "company": "Acme"}, {"personal": {}}) == {"a": "No"}
    assert "visa" in sent["text"] and "Gender" not in sent["text"] and "disability" not in sent["text"]
