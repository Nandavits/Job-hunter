import json

import jobhunter.llm as llm


class FakeResp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data
        self.text = json.dumps(data)

    def json(self):
        return self._data


def _patch(monkeypatch, replies, seen):
    import requests

    def post(url, json=None, timeout=None, headers=None):
        seen.append({"url": url, "body": __import__("copy").deepcopy(json), "headers": headers})
        return replies.pop(0)
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(llm, "record", lambda *a, **k: None)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def _text(t, finish="STOP"):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": t}]}, "finishReason": finish}]}


def test_both_google_key_formats_are_recognised():
    assert llm.is_gemini("AQ.Ab8RN6abc") and llm.is_gemini("AIzaSyABC")
    assert not llm.is_gemini("sk-or-123") and not llm.is_gemini("sk-ant-1")


def test_text_reply_looks_like_claude(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(200, _text("OK"))], seen)
    msg = llm.make_client("AQ.KEY").messages.create(model="claude-sonnet-5-5", max_tokens=10, system="Be short",
                                                    messages=[{"role": "user", "content": "Reply with OK"}])
    assert "".join(getattr(b, "text", "") for b in msg.content) == "OK"
    call = seen[0]
    assert call["url"] == f"{llm.GEMINI_BASE}/models/{llm.GEMINI_MODEL}:generateContent"
    assert call["headers"]["x-goog-api-key"] == "AQ.KEY" and "Authorization" not in call["headers"]
    assert call["body"]["systemInstruction"] == {"parts": [{"text": "Be short"}]}
    assert call["body"]["contents"] == [{"role": "user", "parts": [{"text": "Reply with OK"}]}]


def test_tool_call_and_follow_up(monkeypatch):
    seen = []
    reply = {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": "save", "args": {"a": 1}}, "thoughtSignature": "SIG"}]}, "finishReason": "STOP"}]}
    _patch(monkeypatch, [FakeResp(200, reply), FakeResp(200, _text("done"))], seen)
    client = llm.make_client("AQ.KEY")
    tool = {"name": "save", "description": "d", "input_schema": {"type": "object", "properties": {"a": {"type": "integer"}}}}
    msg = client.messages.create(model="m", max_tokens=100, tools=[tool], tool_choice={"type": "tool", "name": "save"},
                                 messages=[{"role": "user", "content": "go"}])
    block = next(b for b in msg.content if b.type == "tool_use")
    assert dict(block.input) == {"a": 1} and msg.stop_reason == "tool_use"
    first = seen[0]["body"]
    assert first["toolConfig"] == {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["save"]}}
    assert first["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"]["properties"]["a"] == {"type": "integer"}
    # the reply goes back as the model turn, then a tool_result (as tailor.py does)
    client.messages.create(model="m", tools=[tool], messages=[
        {"role": "user", "content": "go"}, {"role": "assistant", "content": msg.content},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block.id, "content": "Rejected"}]}])
    contents = seen[1]["body"]["contents"]
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][0]["functionCall"]["name"] == "save" and contents[1]["parts"][0]["thoughtSignature"] == "SIG"
    assert contents[2]["parts"][0]["functionResponse"] == {"name": "save", "response": {"result": "Rejected"}}


def test_old_api_gets_plain_schema(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(400, {"error": {"message": 'Unknown name "parametersJsonSchema"'}}),
                         FakeResp(200, _text("ok"))], seen)
    tool = {"name": "t", "input_schema": {"type": "object", "additionalProperties": False,
                                          "properties": {"x": {"type": ["string", "null"]}}}}
    llm.make_client("AIzaKEY").messages.create(tools=[tool], messages=[{"role": "user", "content": "x"}])
    fn = seen[1]["body"]["tools"][0]["functionDeclarations"][0]
    assert "parametersJsonSchema" not in fn and "additionalProperties" not in fn["parameters"]
    assert fn["parameters"]["properties"]["x"] == {"type": "string", "nullable": True}


def test_rate_limit_retries_then_works(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(429, {"error": "slow down"}), FakeResp(200, _text("hi"))], seen)
    msg = llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    assert msg.content[0].text == "hi" and len(seen) == 2


def test_daily_limit_counts_as_no_credit(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(429, {"error": {"message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel"}})], seen)
    try:
        llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    except llm.GeminiError as exc:
        assert llm.problem_of(exc) == "credits"
    else:
        raise AssertionError("expected an error")
    assert len(seen) == 1


def test_bad_key_is_reported_as_key_problem(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(401, {"error": {"message": "API key not valid"}})], seen)
    try:
        llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    except llm.GeminiError as exc:
        assert llm.problem_of(exc) == "key"


def test_gone_or_busy_model_moves_to_the_next(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(404, {"error": "no such model"}), FakeResp(503, {"error": "high demand"}),
                         FakeResp(200, _text("ok"))], seen)
    llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    used = [c["url"].split("/models/")[1].split(":")[0] for c in seen]
    assert used == llm.GEMINI_MODELS[:3]


def test_model_named_by_google_is_tried(monkeypatch):
    seen = []
    gone = {"error": {"message": "This model is no longer available. Please update your code to use models/gemini-9-flash for the latest"}}
    _patch(monkeypatch, [FakeResp(404, gone)] * len(llm.GEMINI_MODELS) + [FakeResp(200, _text("ok"))], seen)
    llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    assert seen[-1]["url"].endswith("/models/gemini-9-flash:generateContent")


def test_hanging_model_moves_to_the_next(monkeypatch):
    import requests
    seen = []
    _patch(monkeypatch, [], seen)
    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url)
        if len(calls) == 1:
            raise requests.exceptions.ReadTimeout("slow")
        return FakeResp(200, _text("ok"))
    monkeypatch.setattr(requests, "post", post)
    msg = llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    assert msg.content[0].text == "ok" and calls[1].endswith(f"/models/{llm.GEMINI_MODELS[1]}:generateContent")


def test_gemini_model_setting_is_tried_first(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResp(200, _text("ok"))], seen)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-x")
    llm.make_client("AQ.KEY").messages.create(messages=[{"role": "user", "content": "x"}])
    assert seen[0]["url"].endswith("/models/gemini-x:generateContent")
