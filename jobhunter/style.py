"""Writing style for letters and form answers: plain, short, factual, no typical AI phrasing."""
from __future__ import annotations

import re

STYLE_RULES = """Writing style (very important):
- Write like a real junior data engineer writing their own letter: plain English, short sentences
  (mostly under 20 words), one idea per sentence. Simple words. No marketing tone.
- Every claim must be a concrete fact from the profile: a tool, a task, a number, a result.
  Say "I built dbt models on PostgreSQL for Superset dashboards", not "I have strong expertise in data".
- Do not use these words or phrases: excited, thrilled, passionate, passion, eager, delighted, leverage,
  utilize, spearhead, synergy, dynamic, fast-paced, thrive, cutting-edge, innovative, seamless, robust,
  holistic, journey, landscape, ever-evolving, realm, tapestry, delve, embark, foster, empower, unlock,
  game-changer, world-class, "I am writing to", "I am confident that", "I believe I would be a great fit",
  "perfect fit", "ideal candidate", "unique blend", "proven track record", "track record",
  "strong background", "align(s) with my", "resonates with me", "I would welcome the opportunity",
  "look forward to the opportunity", "make a meaningful impact", "drive impact", "valuable asset",
  "hit the ground running", "wear many hats", "deeply", "truly", "incredibly".
- Also avoid: furthermore, moreover, additionally, comprehensive, meticulous, invaluable, pivotal, showcase,
  honed, navigate, "a testament to", intricate, "in today's", "not only ... but also", "commitment to excellence",
  "I am excited to apply", "with great interest".
- Sound like a person, not a template: mix short and longer sentences, start sentences in different ways,
  name one concrete thing from this ad (a product, team, tool or task) and say plainly why it fits.
  Do not end paragraphs with a summary sentence that repeats what was just said.
- If the profile has a writing_sample (text the candidate wrote themselves), match its voice: how long the
  sentences are, the everyday words it uses, how directly it says things. Do not copy its spelling or
  grammar mistakes, and do not copy its content.
- No dashes as punctuation (no "—" or "–"); use a full stop or a comma instead.
- No rhetorical questions, no exclamation marks, no lists of three adjectives."""

BANNED = re.compile(
    r"\b(excited|thrilled|passionate|passion|eager|delighted|leverag\w*|utili[sz]\w*|spearhead\w*|synerg\w*|"
    r"dynamic|fast-paced|thrive\w*|cutting-edge|innovative|seamless\w*|robust|holistic|journey|landscape|"
    r"ever-evolving|realm|tapestry|delv\w*|embark\w*|foster\w*|empower\w*|unlock\w*|game-changer|world-class|"
    r"perfect fit|ideal candidate|unique blend|track record|strong background|resonates? with|valuable asset|"
    r"meaningful impact|drive impact|hit the ground running|wear many hats|deeply|truly|incredibly|"
    r"furthermore|moreover|additionally|comprehensive|meticulous\w*|invaluable|pivotal|showcas\w*|honed|"
    r"navigat\w*|testament to|intricate|commitment to excellence|with great interest)\b|"
    r"in today's|not only\b.{1,60}\bbut also|"
    r"I am writing to|I am confident that|great fit|aligns? (?:perfectly |well )?with my|"
    r"welcome the opportunity|look forward to the opportunity", re.I)


_EXP = r"(?:expected|anticipated)"
_EXPECTED_RULES = [
    (re.compile(r"\s*\((?:expected|anticipated|voraussichtlich)\)", re.I), ""),                    # "(expected)"
    (re.compile(r"\((?:expected|anticipated|voraussichtlich)(?:\s+(?:graduation|completion|abschluss))?:?\s+(?:in\s+|im\s+)?", re.I), "("),
    (re.compile(r"\b(?:am|is|are)\s+" + _EXP + r"\s+to\s+(graduate|finish|complete)", re.I), r"\1"),  # "I am expected to graduate"
    (re.compile(r"\b" + _EXP + r"\s+to\s+(graduate|finish|complete)", re.I), r"\1"),
    (re.compile(r"\b" + _EXP + r"\s+graduation(?:\s+date)?:?\s*(?:in\s+)?", re.I), "graduating in "),
    (re.compile(r"\b" + _EXP + r"\s+completion(?:\s+date)?:?\s*(?:in\s+)?", re.I), "completing in "),
    (re.compile(r"\b(?:voraussichtliche[rn]?|erwartete[rn]?)\s+(Abschluss|Studienabschluss)", re.I), r"\1"),
    (re.compile(r"\b(?:expected|voraussichtlich)\s+(?=(?:in |im )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|"
                r"dec|märz|mai|okt|dez|\d{4}))", re.I), ""),
]


def drop_expected(text: str) -> str:
    """Never "expected" next to the degree: 'M.Sc. (expected Dec 2026)' -> 'M.Sc. (Dec 2026)'."""
    for rx, new in _EXPECTED_RULES:
        text = rx.sub(new, text)
    return text


def tidy(text: str) -> str:
    """Remove dash punctuation and exclamation marks that make text read as machine-written, and the word
    'expected' before the degree date (the CV says 'December 2026', not 'expected December 2026')."""
    text = drop_expected(text)
    text = re.sub(r"\s*[—–]\s*", ", ", text)
    text = re.sub(r"\s+-\s+", ", ", text)
    # inside a name ("Start up! Trainee Program", "the Start up! community") it ends no sentence
    text = re.sub(r"!(?= (?:[a-zäöü]|(?:Trainee|Graduate|Program|Programme|Programm|Community|Team|Internship)\b))", "", text)
    text = text.replace("!", ".")
    return re.sub(r",\s*,", ",", text).strip()


def problems(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in BANNED.finditer(text)})
