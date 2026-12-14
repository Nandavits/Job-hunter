"""Pocket's long memory (RAG), the fast lane for conversations, and answering in the language Nan spoke."""
from types import SimpleNamespace

import pytest

from jako.brain import Brain, NEEDS_TOOLS
from jako.config import JakoConfig
from jako.memory import Memory
from jako.recall import Recall, _chunks
from jako.skills import Skills
from jako.team import Team


@pytest.fixture
def cfg(tmp_path):
    return JakoConfig(api_key="test", data_dir=tmp_path, hands_token="t" * 32,
                      jobs_database_url=f"sqlite:///{tmp_path / 'jobs.db'}")


@pytest.fixture
def mem(tmp_path):
    return Memory(tmp_path / "jako.db")


def block(**kw):
    return SimpleNamespace(**kw)


def say(text):
    return SimpleNamespace(stop_reason="end_turn", content=[block(type="text", text=text)])


def use(tool, **args):
    return SimpleNamespace(stop_reason="tool_use", content=[block(type="tool_use", id=f"id_{tool}", name=tool, input=args)])


class Script:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return self.answers.pop(0)


class FakeHands:
    def do(self, *a, **k):
        return {"text": "ok"}


def make(cfg, mem, client):
    skills = Skills(cfg, mem)
    b = Brain(cfg, mem, skills=skills, client=client, team=Team(cfg, skills, hands=FakeHands()))
    b.recall.sync()                                   # tests wait for the index instead of a background thread
    return b


def test_memory_finds_an_old_conversation(cfg, mem):
    mem.add_message("voice", "user", "My sister Priya is visiting Berlin on the 20th of December")
    mem.add_message("voice", "assistant", "Nice! I'll keep that in mind.")
    for n in range(20):                               # lots of newer chat pushes it out of the short history
        mem.add_message("voice", "user", f"what is {n} plus {n}")
        mem.add_message("voice", "assistant", f"{2 * n}")
    mem.remember("Nan prefers meetings after 10 am")
    r = Recall(mem, cfg.data_dir)
    assert r.sync() > 20
    hits = r.lookup("when is my sister Priya coming to Berlin?")
    assert any("Priya" in h and "20th of December" in h for h in hits)
    assert r.sync() == 0                              # nothing new: nothing embedded again
    mem.forget("meetings after 10")
    r.sync()
    assert not any("10 am" in it["text"] for it in r._collection().items)   # forgotten facts leave the index


def test_notes_folder_is_searchable(cfg, mem):
    (cfg.data_dir / "jako-knowledge").mkdir()
    (cfg.data_dir / "jako-knowledge" / "visa.md").write_text(
        "My residence permit expires on 31 March 2027.\n\nThe Ausländerbehörde appointment is booked for February.",
        encoding="utf-8")
    r = Recall(mem, cfg.data_dir)
    r.sync()
    assert any("31 March 2027" in h for h in r.lookup("when does my residence permit expire"))


def test_chunks_split_long_documents():
    parts = _chunks("\n\n".join(["word " * 60] * 10), size=700)
    assert len(parts) > 3 and all(len(p) <= 1100 for p in parts)


def test_chat_goes_to_the_fast_model_with_memories(cfg, mem):
    mem.add_message("voice", "user", "My favourite food is Hyderabadi biryani")
    mem.add_message("voice", "assistant", "Good choice!")
    for n in range(15):
        mem.add_message("voice", "user", f"say {n}")
        mem.add_message("voice", "assistant", f"{n}")
    client = Script(say("Hyderabadi biryani, of course!"))
    parts = make(cfg, mem, client).talk("what was my favourite food again?", channel="voice")
    assert parts == [{"who": "jako", "text": "Hyderabadi biryani, of course!"}]
    call = client.calls[0]
    assert call["model"] == cfg.fast_model and len(call["tools"]) == 3
    note = call["messages"][-1]["content"][0]["text"]
    assert "biryani" in note and "reply in English" in note
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}      # the fixed part is cached


def test_fast_model_hands_over_when_it_needs_tools(cfg, mem):
    client = Script(use("hand_over", why="needs the web"), say("Bayern won 2-1."))
    parts = make(cfg, mem, client).talk("who won the football yesterday?", channel="voice")
    assert parts[-1]["text"] == "Bayern won 2-1."
    assert client.calls[0]["model"] == cfg.fast_model and client.calls[1]["model"] == cfg.model


def test_tasks_skip_the_fast_model(cfg, mem):
    client = Script(say("Done."))
    make(cfg, mem, client).talk("open my email and check for recruiters", channel="voice")
    assert client.calls[0]["model"] == cfg.model
    assert NEEDS_TOOLS.search("öffne den Kalender") and not NEEDS_TOOLS.search("how are you doing?")


def test_reply_language_follows_the_speech_recogniser(cfg, mem):
    client = Script(say("నేను బాగున్నాను!"))
    make(cfg, mem, client).talk("ela unnav?", channel="voice", lang="te")
    assert "Nan spoke Telugu: reply in Telugu" in client.calls[0]["messages"][-1]["content"][0]["text"]


def test_system_prompt_stays_the_same_between_questions(cfg, mem):
    client = Script(say("Hi!"), say("Fine."))
    b = make(cfg, mem, client)
    b.talk("hello there", channel="voice")
    b.talk("how are you?", channel="voice")
    assert client.calls[0]["system"] == client.calls[1]["system"]          # so the cache is reused


def test_cv_facts_are_in_the_fixed_instructions(cfg, mem):
    (cfg.data_dir / "jako-knowledge").mkdir()
    (cfg.data_dir / "jako-knowledge" / "my-profile.md").write_text("Project: curaFee Analytics Platform", encoding="utf-8")
    client = Script(say("You built the curaFee Analytics Platform."))
    make(cfg, mem, client).talk("what projects have I done?", channel="voice")
    assert "curaFee Analytics Platform" in client.calls[0]["system"][0]["text"]


def test_on_it_message_in_nans_language(cfg, mem):
    import time as _t
    b = make(cfg, mem, Script())
    b.talk = lambda text, channel, lang=None: _t.sleep(0.5) or [{"who": "jako", "text": "done"}]
    parts = b.talk_soon("ఈ రోజు నేను ఏమి చేయాలి?", wait=0.05, lang="te")
    assert parts[0]["text"].startswith("చేస్తున్నాను")


def test_memory_lookup_never_blocks_a_question(cfg, mem):
    import time as _t
    r = Recall(mem, cfg.data_dir)
    r.sync()
    r._lock.acquire()                                  # re-indexing in progress
    try:
        t = _t.time()
        assert r.lookup("anything", budget=0.3) == []
        assert _t.time() - t < 1.0
    finally:
        r._lock.release()
