"""One place that creates the Claude client.

An Anthropic key (sk-ant-...) talks to Anthropic directly. An OpenRouter key (sk-or-...) is sent to
OpenRouter's Anthropic-compatible endpoint, and model names are translated to OpenRouter's form
(claude-sonnet-5-5 -> anthropic/claude-sonnet-5.5). A Google AI Studio key (AQ... or AIza...) is sent to
Gemini's native endpoint; requests and replies are translated so they look like Claude's (text and tool
calls). Everything else in Job Hunter stays the same.
"""
from __future__ import annotations

import datetime as dt
import json
import re

OPENROUTER_BASE = "https://openrouter.ai/api"


GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
# Free-tier models, tried in this order: the next one is used when a model is gone (404), busy (503) or
# does not answer in time. GEMINI_MODEL in .env is tried first.
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"]
GEMINI_MODEL = GEMINI_MODELS[0]
GEMINI_FALLBACK = GEMINI_MODELS[1]
GEMINI_TIMEOUT = 90


def is_gemini(key: str) -> bool:
    """Google AI Studio keys: new ones start with "AQ.", older ones with "AIza"."""
    return (key or "").strip().startswith(("AIza", "AQ."))


def is_openrouter(key: str) -> bool:
    return (key or "").strip().startswith("sk-or-")


def openrouter_model(model: str) -> str:
    """claude-sonnet-5-5 -> anthropic/claude-sonnet-5.5 (names already in OpenRouter form are kept)."""
    if "/" in model:
        return model
    return "anthropic/" + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model)


# --------------------------------------------------------------------------- AI status
# When the key has no credit left (or is wrong), every AI call fails. Job Hunter then keeps working with
# basic scoring and template letters, and the dashboard shows a warning until an AI call works again.
STATUS_FILE = None          # default: data/ai-status.json (tests point it elsewhere)
NO_CREDIT = re.compile(r"credit balance|insufficient[_ ]credits?|more credits|out of credits|quota|billing|"
                       r"payment required|spend limit|usage limit", re.I)
BAD_KEY = re.compile(r"invalid[ _-]?(x-)?api[ _-]?key|authentication|unauthori[sz]ed|no auth credentials|"
                     r"user not found", re.I)


def _status_path():
    from pathlib import Path
    if STATUS_FILE:
        return Path(STATUS_FILE)
    from .config import DATA_DIR
    return DATA_DIR / "ai-status.json"


def problem_of(exc: Exception) -> str:
    """'credits', 'key' or '' for an error from the AI service."""
    code = getattr(exc, "status_code", None)
    text = f"{exc} {getattr(exc, 'body', '') or ''}"
    if code == 402 or NO_CREDIT.search(text):
        return "credits"
    if code in (401, 403) or BAD_KEY.search(text):
        return "key"
    return ""


def record(problem: str, detail: str = "") -> None:
    """Remember the AI's state for the dashboard ('' = working)."""
    try:
        path = _status_path()
        old = status()
        if not problem:
            if old.get("problem"):
                path.unlink(missing_ok=True)
            return
        if old.get("problem") == problem:
            return
        import logging
        logging.getLogger("jobhunter").warning("AI %s: using basic scoring and template letters until it works again",
                                               "has no credit left" if problem == "credits" else "key not accepted")
        try:
            from .alerts import problem as email_problem
            email_problem(f"ai-{problem}", "Your AI key has no credit left" if problem == "credits"
                          else "Your AI key is not accepted",
                          "Job Hunter keeps searching but uses basic scoring and template cover letters until it "
                          "works again.\n" + ("Top up at openrouter.ai or console.anthropic.com (a free Google AI Studio key has a daily limit: it works again tomorrow)."
                                               if problem == "credits" else "Put a valid key in .env (ANTHROPIC_API_KEY=...).")
                          + f"\n\nService said: {detail[:300]}")
        except Exception:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"problem": problem, "since": dt.datetime.now().isoformat(timespec="minutes"),
                                    "detail": detail[:300]}), encoding="utf-8")
    except OSError:
        pass


def status() -> dict:
    try:
        return json.loads(_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def warning() -> str:
    """Dashboard text for the current AI problem, or ''."""
    problem = status().get("problem")
    if problem == "credits":
        return ("Your AI key has no credit left. Job Hunter keeps searching, but uses basic scoring and template "
                "cover letters until there is credit again (top up at openrouter.ai or console.anthropic.com; a free Google AI Studio key works again the next day). "
                "This message goes away by itself once the AI works again.")
    if problem == "key":
        return ("Your AI key in the .env file is not accepted (wrong or deleted key). Job Hunter keeps searching, but "
                "uses basic scoring and template cover letters. Put a valid key in .env (ANTHROPIC_API_KEY=...).")
    return ""


class _Messages:
    def __init__(self, inner, openrouter: bool):
        self._inner, self._openrouter = inner, openrouter

    def create(self, **kwargs):
        if self._openrouter and "model" in kwargs:
            kwargs["model"] = openrouter_model(kwargs["model"])
        try:
            reply = self._inner.create(**kwargs)
        except Exception as exc:
            problem = problem_of(exc)
            if problem:
                record(problem, str(exc))
            raise
        record("")
        return reply


class _Client:
    def __init__(self, client, openrouter: bool):
        self._client = client
        self.messages = _Messages(client.messages, openrouter)


_OpenRouterClient = _Client


# --------------------------------------------------------------------------- Google AI Studio (Gemini)
# Google's native endpoint (generateContent) with the key in the x-goog-api-key header: it accepts both the
# new "AQ." keys and the old "AIza" keys (the OpenAI-compatible endpoint rejects "AQ." keys).
class GeminiError(Exception):
    def __init__(self, status_code: int, text: str):
        super().__init__(f"Gemini HTTP {status_code}: {text[:400]}")
        self.status_code, self.body = status_code, text


class _Block:
    """Looks like an Anthropic content block (type text or tool_use)."""
    def __init__(self, type: str, **kw):
        self.type = type
        for k, v in kw.items():
            setattr(self, k, v)

    def __repr__(self):
        return f"_Block({self.__dict__})"


class _Reply:
    def __init__(self, content, stop_reason, usage=None):
        self.content, self.stop_reason, self.usage = content, stop_reason, usage


def _get(block, name, default=None):
    return block.get(name, default) if isinstance(block, dict) else getattr(block, name, default)


def _to_gemini(messages) -> list[dict]:
    """Anthropic-style messages -> Gemini contents (text, functionCall, functionResponse)."""
    names, out = {}, []
    for m in messages:
        role = "model" if m["role"] == "assistant" else "user"
        content = m["content"]
        if isinstance(content, str):
            parts = [{"text": content}]
        else:
            parts = []
            for b in content:
                kind = _get(b, "type", "text")
                if kind == "text" and _get(b, "text"):
                    parts.append({"text": _get(b, "text")})
                elif kind == "tool_use":
                    names[_get(b, "id")] = _get(b, "name")
                    part = {"functionCall": {"name": _get(b, "name"), "args": dict(_get(b, "input", {}) or {})}}
                    if _get(b, "thought_signature"):          # Gemini 3 needs it back with the call
                        part["thoughtSignature"] = _get(b, "thought_signature")
                    parts.append(part)
                elif kind == "tool_result":
                    res = _get(b, "content", "")
                    if not isinstance(res, str):
                        res = "\n".join(_get(x, "text", "") for x in res)
                    parts.append({"functionResponse": {"name": names.get(_get(b, "tool_use_id"), "tool"),
                                                       "response": {"result": res}}})
        if not parts:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["parts"].extend(parts)
        else:
            out.append({"role": role, "parts": parts})
    return out


_SCHEMA_KEYS = {"type", "description", "properties", "required", "items", "enum", "format", "nullable",
                "minItems", "maxItems", "minimum", "maximum", "anyOf"}


def _plain_schema(schema):
    """JSON schema -> the subset the older 'parameters' field accepts."""
    if isinstance(schema, dict):
        out = {k: _plain_schema(v) for k, v in schema.items() if k in _SCHEMA_KEYS}
        if "properties" in schema:
            out["properties"] = {k: _plain_schema(v) for k, v in schema["properties"].items()}
        if isinstance(out.get("type"), list):                  # ["string", "null"] -> string, nullable
            kinds = [t for t in out["type"] if t != "null"]
            out["nullable"] = len(kinds) < len(out["type"])
            out["type"] = kinds[0] if kinds else "string"
        return out
    if isinstance(schema, list):
        return [_plain_schema(x) for x in schema]
    return schema


class _GeminiMessages:
    def __init__(self, key: str, model: str = ""):
        self._key, self._model = key, model

    def _post(self, models: list[str], body: dict, tries: int = 4):
        import time
        import requests
        plain, waits, last = False, 0, None
        queue = list(dict.fromkeys(models))
        while queue:
            model = queue[0]
            try:
                resp = requests.post(f"{GEMINI_BASE}/models/{model}:generateContent", json=body, timeout=GEMINI_TIMEOUT,
                                     headers={"x-goog-api-key": self._key, "Content-Type": "application/json"})
            except requests.exceptions.Timeout as exc:      # a model that hangs: try the next one
                last = GeminiError(504, f"{model} did not answer in {GEMINI_TIMEOUT}s ({exc})")
                queue.pop(0)
                continue
            last = GeminiError(resp.status_code, resp.text)
            if resp.status_code in (404, 503):              # gone or busy: next model (Google often names one)
                hint = re.search(r"use models/([\w.\-]+)", resp.text)
                queue.pop(0)
                if hint and hint.group(1) not in queue and resp.status_code == 404:
                    queue.append(hint.group(1))
                continue
            if resp.status_code == 429 and waits < tries - 1 and not re.search(r"per ?day|limit: ?0", resp.text, re.I):
                waits += 1
                time.sleep(15 * waits)                      # free tier: a few requests per minute
                continue
            if resp.status_code == 400 and not plain and "parametersJsonSchema" in resp.text and body.get("tools"):
                plain = True                                # older API: send the schema the old way
                for fn in body["tools"][0]["functionDeclarations"]:
                    fn["parameters"] = _plain_schema(fn.pop("parametersJsonSchema", {}))
                continue
            if resp.status_code >= 400:
                raise last
            return resp.json()
        raise last or GeminiError(503, "no Gemini model answered")

    def create(self, *, model: str = "", max_tokens: int = 2000, system=None, messages=(), tools=None,
               tool_choice=None, **_ignored):
        import os
        chosen = (self._model or os.environ.get("GEMINI_MODEL") or "").strip()
        if chosen.startswith("claude") or "/" in chosen:
            chosen = ""
        models = ([chosen] if chosen else []) + GEMINI_MODELS
        body = {"contents": _to_gemini(messages),
                "generationConfig": {"maxOutputTokens": max(int(max_tokens), 8000)}}
        if system:
            text = system if isinstance(system, str) else "\n".join(_get(b, "text", "") for b in system)
            body["systemInstruction"] = {"parts": [{"text": text}]}
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t.get("description", ""),
                 "parametersJsonSchema": t.get("input_schema", {"type": "object"})} for t in tools]}]
            mode = {"mode": "AUTO"}
            if tool_choice and tool_choice.get("type") == "tool":
                mode = {"mode": "ANY", "allowedFunctionNames": [tool_choice["name"]]}
            elif tool_choice and tool_choice.get("type") == "any":
                mode = {"mode": "ANY"}
            body["toolConfig"] = {"functionCallingConfig": mode}
        data = self._post(models, body)
        cand = (data.get("candidates") or [{}])[0]
        content, calls = [], 0
        for part in (cand.get("content") or {}).get("parts") or []:
            if part.get("thought"):
                continue
            if "functionCall" in part:
                fn = part["functionCall"]
                calls += 1
                content.append(_Block("tool_use", id=fn.get("id") or f"call_{calls}", name=fn.get("name"),
                                      input=fn.get("args") or {}, thought_signature=part.get("thoughtSignature")))
            elif part.get("text"):
                if content and content[-1].type == "text":
                    content[-1].text += part["text"]
                else:
                    content.append(_Block("text", text=part["text"]))
        if not content and cand.get("finishReason") not in (None, "STOP", "MAX_TOKENS"):
            raise GeminiError(200, f"Gemini gave no answer (finishReason {cand.get('finishReason')})")
        stop = "tool_use" if calls else ("max_tokens" if cand.get("finishReason") == "MAX_TOKENS" else "end_turn")
        return _Reply(content, stop, data.get("usageMetadata"))


class _GeminiClient:
    def __init__(self, key: str):
        self.messages = _Messages(_GeminiMessages(key), False)


def make_client(api_key: str):
    key = (api_key or "").strip()
    if is_gemini(key):
        return _GeminiClient(key)
    import anthropic
    if is_openrouter(key):
        return _Client(anthropic.Anthropic(base_url=OPENROUTER_BASE, auth_token=key), True)
    return _Client(anthropic.Anthropic(api_key=key), False)
