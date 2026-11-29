"""One place that creates the Claude client.

An Anthropic key (sk-ant-...) talks to Anthropic directly. An OpenRouter key (sk-or-...) is sent to
OpenRouter's Anthropic-compatible endpoint, and model names are translated to OpenRouter's form
(claude-sonnet-5-5 -> anthropic/claude-sonnet-5.5). Everything else in Job Hunter stays the same.
"""
from __future__ import annotations

import datetime as dt
import json
import re

OPENROUTER_BASE = "https://openrouter.ai/api"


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
                          "works again.\n" + ("Top up at openrouter.ai or console.anthropic.com."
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
                "cover letters until there is credit again (top up at openrouter.ai or console.anthropic.com). "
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


def make_client(api_key: str):
    import anthropic
    key = (api_key or "").strip()
    if is_openrouter(key):
        return _Client(anthropic.Anthropic(base_url=OPENROUTER_BASE, auth_token=key), True)
    return _Client(anthropic.Anthropic(api_key=key), False)
