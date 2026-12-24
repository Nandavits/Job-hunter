"""Humanizer: rewrites machine-sounding text so it reads like the candidate wrote it.

Used on every cover letter after it is drafted (config: tailoring: humanize: true), and on the dashboard's
Humanizer page for any text you paste (a form answer, an email, a LinkedIn message).

With an AI key: a second pass rewrites the text in plain, personal language, keeping every fact and adding
none, in the voice of your writing_sample (profile.yaml) if you gave one. Without a key, or if that fails:
a rule-based pass swaps typical AI words for plain ones and removes dash and exclamation habits.
Facts are never added. Read the result and change a sentence or two in your own words before sending.
"""
from __future__ import annotations

import logging
import re

from .style import problems, tidy

log = logging.getLogger("jobhunter")

SYSTEM = """You rewrite text so it sounds like the candidate wrote it themselves, not like an AI.

Rules:
- Keep every fact exactly: names, tools, numbers, dates, companies, results. Add no new facts, no new claims,
  no new skills. If something in the text is vague, leave it vague; do not invent details.
- Keep the meaning, the language (English stays English, German stays German) and roughly the same length.
- Plain everyday words. Mix short and longer sentences. Start sentences in different ways. Use "I" naturally.
  Contractions (I'm, I've, don't) are fine now and then, not everywhere.
- Remove typical AI habits: em dashes, triple adjectives, "not only ... but also", summary sentences that
  repeat the paragraph, rhetorical questions, exclamation marks, and words like passionate, excited,
  thrilled, eager, leverage, utilize, spearhead, robust, seamless, dynamic, fast-paced, cutting-edge,
  innovative, journey, landscape, delve, foster, furthermore, moreover, additionally, comprehensive,
  meticulous, invaluable, pivotal, showcase, honed, navigate, "testament to", "in today's".
- If a writing_sample is given, match its voice (sentence length, word choice, directness) but not its
  mistakes or its content.
- Keep paragraph breaks. Return only the rewritten text, nothing else."""

# rule-based fallback: typical AI wording -> plain wording
PLAIN = [
    (r"\bI am writing to (express my interest in|apply for)\b", "I'm applying for"),
    (r"\bwith great interest\b", ""),
    (r"\bI am (thrilled|excited|delighted|eager) to\b", "I'd like to"),
    (r"\b(thrilled|excited|delighted)\b", "glad"),
    (r"\bpassionate about\b", "interested in"),
    (r"\bpassion for\b", "interest in"),
    (r"\beager to\b", "keen to"),
    (r"\bleverag(e|ing|ed)\b", lambda m: {"e": "use", "ing": "using", "ed": "used"}[m.group(1)]),
    (r"\butili[sz](e|ing|ed)\b", lambda m: {"e": "use", "ing": "using", "ed": "used"}[m.group(1)]),
    (r"\bspearhead(ed|ing)?\b", lambda m: {"": "lead", "ed": "led", "ing": "leading"}[m.group(1) or ""]),
    (r"\b(furthermore|moreover|additionally),?\s*", ""),
    (r"\bcomprehensive\b", "full"),
    (r"\bmeticulous(ly)?\b", lambda m: "careful" + ("ly" if m.group(1) else "")),
    (r"\binvaluable\b", "very useful"),
    (r"\bpivotal\b", "key"),
    (r"\bshowcas(e|es|ed|ing)\b", lambda m: {"e": "show", "es": "shows", "ed": "showed", "ing": "showing"}[m.group(1)]),
    (r"\bhoned\b", "built up"),
    (r"\bnavigat(e|ing|ed)\b", lambda m: {"e": "handle", "ing": "handling", "ed": "handled"}[m.group(1)]),
    (r"\b(robust|seamless|cutting-edge|innovative|dynamic|fast-paced|world-class)\s+", ""),
    (r"\bis a testament to\b", "shows"),
    (r"\bin today's (?:[\w-]+ )?(world|landscape|environment|market|era),?\s*", ""),
    (r"\bnot only (.{1,60}?) but also\b", r"\1 and"),
    (r"\b(deeply|truly|incredibly)\s+", ""),
    (r"\bI am confident that\b", "I think"),
    (r"\bI believe I would be a great fit\b", "I think I fit this role"),
    (r"\bI would welcome the opportunity to\b", "I'd be glad to"),
    (r"\blook forward to the opportunity to\b", "would be glad to"),
]


def _cap(m) -> str:
    word = m.group(2) or ""
    if m.group(1) and word and ("." in word or word.lower() in ("e.g", "i.e", "etc", "vs", "approx", "ca", "dr", "prof",
                                                                    "nr", "bzw")):
        return m.group(0)                                     # "M.Sc. in", "e.g. dbt": not a new sentence
    return m.group(1) + m.group(3).upper()


def plain(text: str) -> str:
    """Rule-based humanizing (no AI): plain words instead of AI words, no dashes or exclamation marks."""
    out = text
    for pattern, repl in PLAIN:
        out = re.sub(pattern, repl, out, flags=re.I)
    out = tidy(out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"(^|(\S*)[.!?]\s+)([a-z])", _cap, out)                # sentence starts, not "M.Sc. in"
    return out.strip()


def _facts(text: str) -> set[str]:
    """Numbers and capitalised names in a text, to check the rewrite kept them and added none."""
    return set(re.findall(r"\d[\d.,%]*|\b[A-Z][a-zA-Z0-9+#.]{2,}\b", text))


def humanize(text: str, profile: dict | None = None, api_key: str = "", model: str = "claude-sonnet-5-5",
             client=None) -> str:
    """Rewrite text so it reads as written by the candidate. Always returns usable text."""
    text = (text or "").strip()
    if not text:
        return ""
    if api_key or client:
        try:
            if client is None:
                from .llm import make_client
                client = make_client(api_key)
            sample = ((profile or {}).get("writing_sample") or "").strip()
            prompt = (f"<writing_sample>\n{sample[:3000]}\n</writing_sample>\n\n" if sample else "") + \
                     f"<text>\n{text}\n</text>"
            for _ in range(2):
                msg = client.messages.create(model=model, max_tokens=2000, system=SYSTEM,
                                             messages=[{"role": "user", "content": prompt}])
                out = "".join(getattr(b, "text", "") for b in msg.content).strip()
                out = re.sub(r"</?(?:text|rewrite|rewritten|rewritten_text|output|answer|letter)>", "", out).strip()
                if not out or len(out) < 0.5 * len(text):
                    continue
                out = plain(out)                                # catch anything that slipped through
                added = _facts(out) - _facts(text) - _facts(sample)
                if added:                                       # never accept new names or numbers
                    log.info("Humanizer: rewrite added %s, using the safe version", sorted(added)[:5])
                    break
                return out
        except Exception as exc:
            log.info("Humanizer: AI rewrite not available (%s), using the rule-based version", exc)
    return plain(text)


def humanize_paragraphs(paragraphs: list[str], profile: dict | None = None, api_key: str = "",
                        model: str = "claude-sonnet-5-5", client=None) -> list[str]:
    """A whole letter at once (so the voice is consistent), split back into paragraphs."""
    if not paragraphs:
        return paragraphs
    out = humanize("\n\n".join(paragraphs), profile, api_key, model, client)
    parts = [p.strip() for p in re.split(r"\n\s*\n", out) if p.strip()]
    return parts if parts else paragraphs


__all__ = ["humanize", "humanize_paragraphs", "plain", "problems"]
