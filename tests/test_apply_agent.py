from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from jobhunter import apply_agent
from jobhunter.autofill import FillReport

FIX = Path(__file__).parent / "fixtures" / "forms"


class FakeAgentAI:
    """Behaves like the model: reads the snapshot it is given and returns actions."""
    def __init__(self):
        self.snapshots = []

    def create(self, **kw):
        import json, re
        text = kw["messages"][0]["content"]
        snap = json.loads(re.search(r"The form now: (\{.*\})", text, re.S).group(1))
        self.snapshots.append(snap)
        fid = {f.get("label", "").split(" *")[0].strip(): f["id"] for f in snap["fields"]}
        btn = {b["text"]: b["id"] for b in snap["buttons"]}
        if "Phone" in fid:                              # step 1: fix phone, upload CV, go on
            actions = [{"type": "set", "field": fid["Phone"], "value": "+49 163 1680517",
                        "reason": "site says phone invalid"},
                       {"type": "upload", "field": fid["Resume / CV"], "value": "cv"},
                       {"type": "next", "button": btn["Next"]}]
        else:                                           # step 2: salary, then TRY to submit and to tick consent
            actions = [{"type": "set", "field": fid["Salary expectation"], "value": "55,000 - 60,000 EUR per year"},
                       {"type": "next", "button": btn.get("Submit application", "x")},
                       {"type": "set", "field": fid.get("Create a password", "x"), "value": "secret"},
                       {"type": "done", "value": "complete up to submit"}]
        return NS(content=[NS(type="tool_use", id="1", input={"actions": actions})])


@pytest.fixture
def page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        p = browser.new_page()
        p.goto((FIX / "two_step.html").as_uri())
        yield p
        browser.close()


def test_agent_fixes_errors_walks_steps_and_never_submits(page, tmp_path, monkeypatch):
    from jobhunter import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    cv = tmp_path / "CV_Nanda.pdf"
    cv.write_bytes(b"%PDF-1.4")
    ai = FakeAgentAI()
    report = FillReport()
    log = apply_agent.run(page, {"title": "Data Analyst", "company": "Acme"}, {"personal": {}},
                          {"cv": str(cv)}, report, client=NS(messages=ai))
    state = page.evaluate("""() => ({phone: phone.value, cv: cv.files.length, salary: salary.value, pw: pw.value,
                                     consent: consent.checked, submitted: !!window.submitted})""")
    assert state == {"phone": "+49 163 1680517", "cv": 1, "salary": "55,000 - 60,000 EUR per year", "pw": "",
                     "consent": False, "submitted": False}
    assert any("was: 12345" in line for line in report.filled)              # it saw and fixed its own mistake
    assert "next step (Next)" in log and log[-1].startswith("stopped before 'Submit application'")
    # the site's error text reached the AI; consent and password fields were never shown to it
    first = ai.snapshots[0]
    assert any("valid phone" in (f.get("error") or "") for f in first["fields"])
    second = [f.get("label", "") for f in ai.snapshots[1]["fields"]]
    assert not any("password" in l.lower() or "privacy" in l.lower() for l in second)


@pytest.mark.parametrize("text,ok", [("Next", True), ("Weiter", True), ("Save and continue", True),
                                     ("Submit application", False), ("Apply now", False), ("Absenden", False),
                                     ("Jetzt bewerben", False), ("Continue to submit", False)])
def test_only_next_step_buttons_can_be_clicked(text, ok):
    assert apply_agent.allowed_button(text) is ok
