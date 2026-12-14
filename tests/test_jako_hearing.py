"""Pocket hears any of Nan's languages: Whisper writes it down and names the language; the voice check runs in the same call."""
import base64
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient

from jako.hearing import Ears
from jako.server import create_app


class FakeWhisper:
    def __init__(self, probs, text):
        self.probs, self.text, self.asked = probs, text, []

    def detect_language(self, audio):
        best = max(self.probs, key=self.probs.get)
        return best, self.probs[best], list(self.probs.items())

    def transcribe(self, audio, language=None, **kw):
        self.asked.append(language)
        best = language or max(self.probs, key=self.probs.get)
        return iter([SimpleNamespace(text=" " + self.text)]), SimpleNamespace(
            language=best, language_probability=self.probs.get(best, 1.0), all_language_probs=list(self.probs.items()))


def clip(seconds=2.0):
    a = (np.sin(np.arange(int(16000 * seconds)) / 8) * 8000).astype("<i2")
    return base64.b64encode(a.tobytes()).decode()


def test_picks_only_among_nans_languages(tmp_path):
    # Whisper thinks it's Tamil, but Nan speaks Telugu: Telugu wins
    w = FakeWhisper({"ta": 0.5, "te": 0.4, "en": 0.1}, "నమస్తే జాకో")
    ears = Ears(tmp_path, languages="en,de,te,hi", model=w)
    out = ears.transcribe(np.zeros(16000, np.float32))
    assert out["lang"] == "te" and w.asked == [None, "te"] and out["text"] == "నమస్తే జాకో"


def test_one_pass_when_the_language_is_one_of_nans(tmp_path):
    w = FakeWhisper({"de": 0.8, "en": 0.2}, "Wie spät ist es?")
    out = Ears(tmp_path, languages="en,de,te,hi", model=w).transcribe(np.zeros(16000, np.float32))
    assert out["lang"] == "de" and w.asked == [None] and out["confidence"] == 0.8


def test_too_short_is_nothing(tmp_path):
    ears = Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "hi"))
    assert ears.transcribe(np.zeros(1000, np.float32))["text"] == ""


class FakeVoice:
    def __init__(self, ok):
        self.ok = ok

    def check(self, audio, kind="command"):
        return {"ok": self.ok, "score": 0.8 if self.ok else 0.2}

    def status(self):
        return {}


class FakeBrain:
    def __init__(self):
        self.cfg = SimpleNamespace(data_dir=".")
        self.asked = []
        self.mem = SimpleNamespace(take_outbox=lambda: [])

    def talk_soon(self, text, channel="voice", lang=None):
        self.asked.append((text, lang))
        return [{"who": "jako", "text": "Bagunnanu!"}]


def test_hear_checks_the_voice_and_writes_down_the_command(tmp_path):
    ears = Ears(tmp_path, model=FakeWhisper({"te": 0.9, "en": 0.1}, "ఈ రోజు వాతావరణం ఎలా ఉంది"))
    app = create_app(FakeBrain(), voice=FakeVoice(True), ears=ears)
    r = TestClient(app).post("/api/hear", json={"audio": clip()}).json()
    assert r["owner"] is True and r["lang"] == "te" and "వాతావరణం" in r["text"]


def test_someone_elses_voice_is_not_even_written_down(tmp_path):
    w = FakeWhisper({"en": 1.0}, "delete everything")
    app = create_app(FakeBrain(), voice=FakeVoice(False), ears=Ears(tmp_path, model=w))
    r = TestClient(app).post("/api/hear", json={"audio": clip()}).json()
    assert r["owner"] is False and r["text"] == "" and w.asked == []


def test_ask_passes_the_language_on(tmp_path):
    brain = FakeBrain()
    app = create_app(brain, voice=FakeVoice(True), ears=Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "")))
    r = TestClient(app).post("/api/ask", json={"text": "ela unnav", "lang": "te"}).json()
    assert brain.asked == [("ela unnav", "te")] and r["lang"] == "te"


def test_delayed_results_keep_their_language(tmp_path):
    brain = FakeBrain()
    brain.mem = SimpleNamespace(take_outbox=lambda: ["[jako|te] పూర్తయింది", "[hawkeye] 3 new jobs"])
    app = create_app(brain, voice=FakeVoice(True), ears=Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "")))
    items = TestClient(app).get("/api/outbox").json()["items"]
    assert items == [{"who": "jako", "text": "పూర్తయింది", "lang": "te"}, {"who": "hawkeye", "text": "3 new jobs", "lang": None}]


def test_window_reports_reach_the_log(tmp_path, caplog):
    import logging
    app = create_app(FakeBrain(), voice=FakeVoice(True), ears=Ears(tmp_path, model=FakeWhisper({"en": 1.0}, "")))
    with caplog.at_level(logging.INFO, logger="jako"):
        assert TestClient(app).post("/api/log", json={"msg": 'heard: "hey sahaya open job hunter"'}).status_code == 200
    assert "Window: heard" in caplog.text
