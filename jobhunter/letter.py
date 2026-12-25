"""What a cover letter must never say. Counted on the letters sent up to 24 Dec 2026: most of them listed what the
candidate has NOT done ("My main gap is ..."), and some told the recruiter that a program wrote them ("The ad text
I saw was cut off", "This is based on your alert for ..."). A letter shows what fits; the CV carries the facts.

weak_sentences()  finds such sentences (the AI then writes the letter again)
strip_weak()      last resort: takes them out

A pattern needs a clear sign of missing EXPERIENCE. "I never publish a number I have not checked", "gaps are found
before the refresh" or "an alert goes to Slack" are good sentences and stay.
"""
from __future__ import annotations

import re

_ABBREVIATION = re.compile(r"(?:\b(?:M\.Sc|B\.Sc|B\.Tech|M\.A|B\.A|Dr|Prof|Co|St|Nr|Inc|Ltd|ca|bzw|etc|vs|approx|e\.g|i\.e)"
                           r"|(?<![\w.])\w|\b\w\.\s?\w|\b\d{1,2})\.$", re.I)

_DONE = (r"(?:used|worked|built|deployed|held|prepared|trained|done|written|set up|managed|created|touched|tried|led|owned|"
         r"evaluated|analysed|analyzed|handled|run|modelled|modeled|maintained|developed|implemented|had)\b")
_KNOW = (r"(?:experience|knowledge|exposure|background|examples?|projects?|skills?|expertise|practice|"
         r"work (?:to (?:show|point)|in|with))\b")
_LACKS = re.compile(
    # "I have not (yet) used ...", "I've not used ...", "I have never built ..."
    r"\bI(?:'ve| have)?(?: also| still)? ?(?:have )?(?:not|haven't|n't|never)(?: yet| also| ever)? " + _DONE + r"|"
    r"\b(?:I|and|but)(?: also| still)? (?:have not|haven't)(?: yet| also)? " + _DONE + r"|\bgap on my side\b|"
    r"\bI(?:'ve| have) yet to\b|\bnot yet (?:used|worked|built|held|done)\b|"
    # "I have no / little / limited ... experience"
    r"\bI(?: also| currently)? (?:have|had|bring) (?:only |very )?(?:no|little|limited|basic|not much|less)\b[^.;]{0,70}?\b" + _KNOW + r"|"
    r"\bI (?:do not|don't)(?: yet| also)? have\b[^.;]{0,60}?\b" + _KNOW + r"|\bI(?: also)? (?:do not|don't)(?: yet)? know\b|"
    r"\bI (?:cannot|can't|can not) (?:yet )?(?:say|judge|tell|claim|show|offer|point)\b|\bI(?: still)? lack\b|\bmy lack of\b|"
    r"\bI(?:'m| am) not (?:yet )?(?:familiar|experienced|fluent)\b|"
    r"\bexperience\b[^.;]{0,40}\b(?:is|are) (?:still )?(?:limited|basic|small)\b|\b(?:limited|little) experience\b|"
    # "my main gap", "The gap is Databricks"
    r"\bmy (?:main |biggest |only |honest |real )?gaps?\b|\b(?:the|a|one) (?:main |biggest |only |real |honest )gaps? (?:is|are|for me|here)\b|"
    r"^(?:the|one|a) gaps? (?:is|are|I)\b|\babout (?:the|my|one|a) gaps?\b|\bclose (?:that|this) gap\b|"
    # "... is new to me", "I am new to ..."
    r"\b(?:is|are|was|were|be|'s|still|mostly|quite) new to me\b|\bI(?:'m| am) (?:still |quite |fairly )?new to\b|"
    r"\bnew (?:tool|area|field|territory|domain|topic) for me\b|\bI (?:still |would |will )?(?:need|have) to learn\b|"
    r"\b(?:something|a tool) I(?: still)? need to learn\b|"
    # compared with what the ad asks for
    r"\b(?:shorter|less|fewer)\b[^.;]{0,40}\bthan\b[^.;]{0,40}\b(?:years?|the ad|you ask|you want|required)\b|"
    r"\bfalls? (?:a little |a bit |slightly )?short of\b|"
    r"\bmy (?:closest|nearest) (?:work|thing|match|example|experience)\b(?! (?:partner|colleague|contact))|\bnearest thing I have\b|"
    r"\bso far\b[^.;]{0,90}(?:, |\bbut )not\b|\bmy degrees? (?:is|are) not\b|"
    # German
    r"\b(?:keine?r?|kaum|wenig|geringe|nur erste|nur wenig)\s(?:[\wäöüß-]+\s){0,3}(?:Erfahrung\w*|Kenntnisse|Praxis|Berührung\w*)|"
    r"\b(?:habe ich|ich habe)\b[^.,;]{0,80}\b(?:noch|bisher|bislang)\s(?:nicht|nie|kein\w*)\b|\bhabe ich\b[^.,;]{0,60}\bnoch nie\b|"
    r"\bkenne ich (?:noch )?nicht\b|\bnicht Teil meiner\b|"
    r"\b(?:größte|einzige|wichtigste|meine|eine) Lücke\b|\bneu für mich\b|\bfür mich (?:noch |ganz )?neu\b|\bNeuland\b|\b(?:ist|sind|wäre|wären) mir (?:noch )?neu\b|"
    r"\bmüsste ich (?:mir )?(?:noch |erst )?(?:lernen|erarbeiten|aneignen)\b|\bfehl(?:t|en) mir\b(?=[^.]{0,30}\b(?:Erfahrung|Kenntnis|Praxis|noch))",
    re.I)
_FINE = re.compile(r"\b(?:is|are|was|were)(?: not|n't) new to me\b|\bnicht neu für mich\b", re.I)

# The machine behind the letter: the ad was cut off, a job alert, "my profile says".
_AD = r"\b(?:the|your|this) (?:job )?(?:ad|posting|advert|advertisement)\b(?: text)?"
_MACHINE = re.compile(
    r"</?(?:rewrite|rewritten|text|letter|output|answer)\w*>|\bad text (?:I|is|was)\b|"
    + _AD + r"[^.;]{0,60}?\b(?:is|was|were|seems|looks) (?:very |quite |rather )?(?:short|cut|truncated|incomplete)\b|"
    + _AD + r"[^.;]{0,20}\b(?:gives|gave|lists|names|contains|has|had)\b (?:me )?(?:only|just|few|little|no)\b|"
    + _AD + r"[^.;]{0,20}\b(?:does not|doesn't|did not) (?:say|name|mention|list|give)\b|"
    r"\bbased (?:this|my) (?:letter|application) on the\b|\b(?:wrote|written) this letter (?:from|around)\b|"
    r"\b(?:go|going|read|reading)\b[^.;]{0,30}\b(?:by|from) (?:the|its) (?:job )?title\b|\bread the title\b|"
    r"\b(?:job|LinkedIn|Indeed|StepStone|search|my) alert\b|\bbased on your alert\b|\bthe alert came from my search\b|"
    r"\bmy profile (?:says|states|shows|lists)\b|\bas an AI\b|"
    r"\b(?:Anzeigentext|Jobalarm|Job-Alert)\b|"
    r"\b(?:die|Ihre|eure|deine) (?:Anzeige|Ausschreibung|Stellenanzeige)\b[^.;]{0,30}\b(?:ist|war) (?:sehr |recht )?(?:kurz|gekürzt|"
    r"abgeschnitten|unvollständig)\b", re.I)

# Doubts about the place, raised by the candidate.
_PLACE = re.compile(
    r"\b(?:about|discuss|clarify)\b[^.;]{0,45}\b(?:location|relocation)\b(?! (?:data|analy|intelligence))|"
    r"\b(?:whether|if) [^.;]{0,30}\bremote (?:work )?(?:is|would be) possible\b|\bwhether remote\b|"
    r"\bhow the (?:role|job|location) (?:could|would) work\b|\blocation (?:is|would be) (?:the|a|my) (?:main|open|only) (?:point|question|issue)\b|"
    r"\blocation\b[^.;]{0,60}\btalk (?:it |this |that )?through\b|\blocation\b[^.;]{0,40}\bwhile I (?:live|am based)\b|\bI would (?:need|have) to relocate\b|"
    r"\b(?:über|bezüglich) (?:den|des) (?:Standort|Arbeitsort)s?\b[^.;]{0,30}\b(?:sprechen|reden|klären)", re.I)

_GERMAN = re.compile(r"\b(?:my German|German (?:is|level|skills)|speak(?:ing)? German|learn(?:ing)? German)\b|"
                     r"\b(?:mein Deutsch|meine Deutschkenntnisse|spreche (?:ich )?Deutsch|lerne (?:ich )?Deutsch|Deutsch (?:ist|auf))\b", re.I)
_LOW_LEVEL = re.compile(r"\b(?:A1|A2|B1)\b|\b(?:basic|beginner|learning|improving|still|not fluent)\b|"
                        r"\b(?:lerne|verbessere|ausbaufähig|noch)\b", re.I)
# A sentence that only makes sense after the one before it.
_FOLLOWS = re.compile(r"^(?:That said|However|Still|But|Even so|Yet|It|That|This|These|Those|They|Both|Dennoch|Trotzdem|Allerdings|"
                      r"Aber|Jedoch|Das|Dies\w*|Daher)\b", re.I)


def sentences(text: str) -> list[str]:
    """Sentences of a paragraph; 'M.Sc. Data Science', 'GmbH & Co. KG' and 'z. B. Airflow' are not cut."""
    out: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        if out and (_ABBREVIATION.search(out[-1]) or part[:1].islower()):
            out[-1] += " " + part
        elif part:
            out.append(part)
    return out


def weakness(sentence: str, german_asked: bool = False) -> str:
    """'' or why this sentence works against the candidate."""
    sentence = re.sub(r"\b(\w)\.\s?(\w)\.", r"\1\2", (sentence or "").replace("’", "'"))      # 'z. B.' -> 'zB'
    if _MACHINE.search(sentence):
        return "talks about the ad text, an alert or the profile"
    if _LACKS.search(_FINE.sub(" ", sentence)):
        return "says what the candidate has not done"
    if _PLACE.search(sentence):
        return "raises a doubt about the location"
    if not german_asked and _GERMAN.search(sentence) and _LOW_LEVEL.search(sentence):
        return "mentions the German level although the ad does not ask for German"
    return ""


def weak_sentences(paragraphs: list[str], german_asked: bool = False) -> list[tuple[str, str]]:
    """[(why, sentence)] for a whole letter."""
    found = [(weakness(s, german_asked), s) for p in paragraphs or [] for s in sentences(p)]
    return [f for f in found if f[0]]


def strip_weak(paragraphs: list[str], german_asked: bool = False, also=None) -> list[str]:
    """The letter without those sentences (also: another test, True = take the sentence out), and without a sentence
    that only continues one of them ("That said, I know its concepts well."). An empty paragraph is left out."""
    out = []
    for p in paragraphs or []:
        kept, dropped = [], False
        for s in sentences(p):
            dropped = bool(weakness(s, german_asked) or (also and also(s)) or (dropped and _FOLLOWS.search(s)))
            if not dropped:
                kept.append(s)
        if kept:
            out.append(" ".join(kept))
    return out


_DAILY = re.compile(r",? (?:in|for) (?:my |the )?(?:daily|everyday|day-to-day) (?:use|work)\b|,? (?:every (?:single )?|each )(?:working )?day\b|"
                    r",? on a (?:daily|day-to-day) basis\b|(?<=\bmy )(?:daily|everyday|day-to-day) (?=work\b)|"
                    r"(?<=work) daily(?= with\b)|(?<=use) daily\b|\bdaily (?=use\b)|,? täglich\b|,? jeden tag\b|"
                    r"(?<=meine )tägliche (?=arbeit)|,? im täglichen einsatz\b", re.I)


def no_daily_claims(text: str, sometimes: list[str]) -> str:
    """'Kafka in daily use' is not true for a tool the person uses only now and then (profile: used_sometimes). Only
    sentences that name such a tool are changed; 'I write SQL every day' stays."""
    names = [n for n in sometimes or [] if str(n).strip()]
    if not text or not names:
        return text
    tool = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(str(n)) for n in names) + r")(?!\w)", re.I)
    parts = re.split(r"(?<=[.!?])(\s+)", text)
    return "".join(_DAILY.sub("", p) if tool.search(p) else p for p in parts)


def calm_frequency(result, profile: dict) -> None:
    """The same for a finished CV and letter (summary, paragraphs, rewritten bullets)."""
    some = profile.get("used_sometimes") or []
    if not some:
        return
    result.summary = no_daily_claims(getattr(result, "summary", ""), some)
    result.letter_paragraphs = [no_daily_claims(p, some) for p in result.letter_paragraphs]
    result.rewrites = {k: no_daily_claims(v, some) for k, v in (getattr(result, "rewrites", None) or {}).items()}
