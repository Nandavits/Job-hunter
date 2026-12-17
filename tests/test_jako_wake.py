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
    run(magic() + talk(10), w, now)                              # Pocket is speaking: its own voice is ignored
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
