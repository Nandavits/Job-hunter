"""'Hey Pocket' on the laptop: nothing is kept before the wake word; one clip per command; fingerprinted model."""
import hashlib

import numpy as np
import pytest

from jako import wake


class FakeSpotter:
    """Says 'wake word heard' when a block is marked with the value 0.5 in its first sample."""
    def create_stream(self):
        return type("S", (), {"blocks": [], "accept_waveform": lambda self, rate, b: self.blocks.append(b)})()
    def is_ready(self, s): return bool(s.blocks)
    def decode_stream(self, s): s.hit = any(abs(b[0] - 0.5) < 1e-6 for b in s.blocks); s.blocks.clear()
    def get_result(self, s): return "HEY_POCKET" if getattr(s, "hit", False) else ""
    def reset_stream(self, s): s.hit = False


def quiet(n=1): return [np.zeros(wake.BLOCK, np.float32) for _ in range(n)]
def talk(n=1): return [np.full(wake.BLOCK, 0.2, np.float32) for _ in range(n)]
def magic(): b = np.full(wake.BLOCK, 0.2, np.float32); b[0] = 0.5; return [b]


def run(blocks, w, now):
    for b in blocks:
        now[0] += 0.1
        w.feed(b)


def test_only_speech_after_the_wake_word_is_sent():
    got, woke, now = [], [], [0.0]
    w = wake.Wake(FakeSpotter(), got.append, on_wake=lambda: woke.append(1), clock=lambda: now[0])
    run(quiet(5) + talk(30) + quiet(15), w, now)                 # talking without the wake word: nothing
    assert got == [] and woke == []
    run(magic() + talk(20) + quiet(12) + talk(20), w, now)       # wake word, a command, silence, more talk
    assert len(woke) == 1 and len(got) == 1
    assert 2.0 <= len(got[0]) / wake.RATE <= 4.0                 # the command (+ a short lead-in), not the later talk


def test_follow_up_without_the_wake_word_and_mute_while_speaking():
    got, now = [], [0.0]
    w = wake.Wake(FakeSpotter(), got.append, clock=lambda: now[0])
    w.mute(2.0)
    run(talk(11), w, now)                                        # Pocket is speaking: its own voice is ignored
    assert got == [] and w.mode == "idle"
    now[0] = 5.0
    w.follow_up(7)
    run(quiet(3) + talk(8) + quiet(12), w, now)                  # "send it", no wake word needed
    assert len(got) == 1
    now[0] = 60.0
    run(talk(20) + quiet(12), w, now)                            # later talk: ignored again
    assert len(got) == 1


def test_model_is_only_used_when_the_fingerprint_matches(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError):
        wake.model_files(tmp_path, fetch=lambda url: b"not the model")
    assert not list((tmp_path / "wake").glob("**/*.onnx"))
    assert wake.MODEL_URL.startswith("https://github.com/k2-fsa/sherpa-onnx/releases/") and len(wake.MODEL_SHA256) == 64


def test_wake_endpoint_needs_the_laptop_token_and_answers(tmp_path):
    from fastapi.testclient import TestClient
    from jako.server import create_app

    class Brain:
        cfg = type("C", (), {"hands_token": "t" * 40, "cloud": False, "data_dir": tmp_path})()
        team = type("T", (), {"hands": object()})()
        def talk(self, text, channel="voice", lang=None): return [{"who": "jako", "text": f"You said {text}"}]
    voice = type("V", (), {"check": lambda self, audio, kind: {"ok": True, "score": 1.0}})()
    ears = type("E", (), {"available": lambda self: True, "model_name": "x", "languages": ["en"],
                          "transcribe": lambda self, audio: {"text": "open my email", "lang": "en"}})()
    c = TestClient(create_app(Brain(), voice=voice, ears=ears))
    clip = {"audio": wake.to_b64(np.zeros(1600, np.float32))}
    assert c.post("/api/wake", json=clip).status_code == 401
    out = c.post("/api/wake", json=clip, headers={"X-Jako-Token": "t" * 40}).json()
    assert out == {"owner": True, "heard": "open my email", "lang": "en", "reply": "You said open my email"}


# ---------------------------------------------------------------- answers that start at once
def test_sentences_are_handed_on_while_the_answer_is_written():
    from jako.brain import Sentences
    got = []
    s = Sentences(got.append)
    for piece in ["Yes. It is ", "sunny in Berlin today. Take", " sunglasses with you!\n", "---\n", "| a | table |"]:
        s.feed(piece)
    assert got == ["Yes. It is sunny in Berlin today.", "Take sunglasses with you!"]      # short "Yes." joins; no table
    s.flush()
    assert len(got) == 2
    held = []
    s = Sentences(held.append, lag=1)                       # the newest sentence waits: it can still be dropped
    s.feed("Let me look that up for you. ")
    assert held == []
    s.drop(); s.flush()
    assert held == []


class _Stream:
    def __init__(self, msg, pieces): self.msg, self.text_stream = msg, pieces
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_message(self): return self.msg


def test_brain_speaks_before_the_tool_has_finished(tmp_path):
    from types import SimpleNamespace as NS
    from jako.brain import Brain
    from jako.config import JakoConfig
    from jako.memory import Memory
    order = []
    answers = [
        (NS(content=[NS(type="text", text="I'll check the weather for you."), NS(type="tool_use", id="1", name="weather", input={})],
            stop_reason="tool_use"), ["I'll check the ", "weather for you."]),
        (NS(content=[NS(type="text", text="It is sunny, twenty degrees.")], stop_reason="end_turn"),
         ["It is sunny, ", "twenty degrees."]),
    ]

    class Messages:
        def stream(self, **kw):
            msg, pieces = answers.pop(0)
            return _Stream(msg, pieces)
        def create(self, **kw): raise AssertionError("a listening Pocket reads the words as they come")

    class Skills:
        def run(self, name, args): order.append("tool"); return "sunny, 20 degrees"
    cfg = JakoConfig(api_key="k", data_dir=tmp_path, fast_model="", no_recall=True) if "no_recall" in JakoConfig.__dataclass_fields__ \
        else JakoConfig(api_key="k", data_dir=tmp_path, fast_model="")
    brain = Brain(cfg, Memory(tmp_path / "m.db"), skills=Skills(), client=NS(messages=Messages()),
                  team=NS(hands=None, stop_gen=0))
    brain.recall = NS(lookup=lambda *a, **k: [], recent_ids=lambda c: [], sync_later=lambda: None)
    parts = brain.talk_stream("what is the weather in Berlin", lambda s: order.append(s))
    assert order == ["I'll check the weather for you.", "tool", "It is sunny, twenty degrees."]
    assert parts[-1]["text"] == "It is sunny, twenty degrees."


def test_stream_endpoint_sends_sentences_then_marks_them_spoken(tmp_path):
    import json
    from fastapi.testclient import TestClient
    from jako.server import create_app

    class Brain:
        cfg = type("C", (), {"hands_token": "t" * 40, "cloud": False, "data_dir": tmp_path})()
        team = type("T", (), {"hands": object()})()
        def talk_stream(self, text, emit, channel="voice", lang=None):
            emit("First sentence here."); emit("Second sentence here.")
            return [{"who": "iron_man", "text": "The laptop is on."},
                    {"who": "jako", "text": "First sentence here. Second sentence here.\n---\nwritten part"}]
    voice = type("V", (), {"check": lambda self, audio, kind: {"ok": True, "score": 1.0}})()
    ears = type("E", (), {"available": lambda self: True, "model_name": "x", "languages": ["en"],
                          "transcribe": lambda self, audio: {"text": "hello", "lang": "en"}})()
    c = TestClient(create_app(Brain(), voice=voice, ears=ears))
    clip = {"audio": wake.to_b64(np.zeros(1600, np.float32))}
    assert c.post("/api/wake/stream", json=clip).status_code == 401
    for r in (c.post("/api/wake/stream", json=clip, headers={"X-Jako-Token": "t" * 40}),
              c.post("/api/ask/stream", json={"text": "hello"})):
        assert "event-stream" in r.headers["content-type"]
        evs = [json.loads(row[5:]) for row in r.text.split("\n\n") if row.startswith("data:")]
        says = [e["say"] for e in evs if "say" in e]
        assert says == ["First sentence here.", "Second sentence here."]
        done = evs[-1]
        assert done["done"] and [p["spoken"] for p in done["parts"]] == [False, True]


def test_talker_speaks_as_it_comes_and_hey_pocket_cuts_it_off():
    now = [0.0]
    lines = []
    proc = type("P", (), {"stdin": type("S", (), {"write": lambda self, b: lines.append(b.decode()), "flush": lambda self: None})(),
                          "poll": lambda self: None})()
    voice = wake.Voice(start=lambda: proc, clock=lambda: now[0]); voice.off = False
    w = wake.Wake(FakeSpotter(), lambda clip: None, clock=lambda: now[0])
    box = {}

    def ask(clip):
        yield {"owner": True, "heard": "tell me a story"}
        yield {"say": "Once upon a time."}
        box["t"].interrupt()                                 # "Hey Pocket" while it is speaking
        yield {"say": "This is never spoken."}
        yield {"done": True, "parts": [{"who": "jako", "text": "x", "spoken": False}]}
    box["t"] = t = wake.Talker(w, voice, ask)
    t.handle(None)
    assert lines == ["Once upon a time.\n", wake.STOP_MARK + "\n"] and voice.until == 0.0

    lines.clear()
    t = wake.Talker(w, voice, lambda clip: iter([{"say": "One."}, {"done": True, "parts": [
        {"who": "jako", "text": "One.", "spoken": True}, {"who": "iron_man", "text": "Laptop done.\n---\nlong text", "spoken": False}]}]))
    t.handle(None)
    assert lines == ["One.\n", "Laptop done.\n"] and w.muted_until > now[0]


def test_wake_word_is_heard_while_pocket_speaks_but_its_own_voice_is_not_a_command():
    now, got, woke = [0.0], [], []
    w = wake.Wake(FakeSpotter(), got.append, on_wake=lambda interrupted: woke.append(interrupted), clock=lambda: now[0])
    w.mute(30); w.follow_up(40)
    run(talk(20) + quiet(15), w, now)                        # Pocket's own voice from the speakers: nothing
    assert got == [] and woke == []
    run(magic() + talk(10) + quiet(12), w, now)              # "Hey Pocket, stop" in the middle of the answer
    assert woke == [True] and len(got) == 1 and w.muted_until == 0.0
