"""What a cover letter must never say. Counted on the letters sent up to 24 Dec 2026: most of them listed what the
candidate has NOT done ("My main gap is ..."), and some told the recruiter that a program wrote them ("The ad text
I saw was cut off", "This is based on your alert for ..."). A letter shows what fits; the CV carries the facts.

weak_sentences()  finds such sentences (the AI then writes the letter again)
strip_weak()      last resort: takes them out
"""
from __future__ import annotations

import re

_ABBREVIATION = re.compile(r"(?:\b(?:M\.Sc|B\.Sc|B\.Tech|M\.A|B\.A|Dr|Prof|Co|St|Nr|Inc|Ltd|ca|bzw|etc|vs|approx|e\.g|i\.e|z\.\s?B|d\.\s?h|"
                           r"u\.\s?a)|\b\d{1,2})\.$", re.I)

# Things the candidate lacks, said by the candidate.
_LACKS = re.compile(
    r"\bI(?:'ve| have)?(?: also| still| currently)? (?:have not|haven't|not yet|have never|never|have no|have only|do not|don't|did not|didn't|lack|cannot|can't|"
    r"am not|am missing|am still missing)\b(?! (?:just|only)\b)|\bI(?:'m| am) not (?:yet )?(?:familiar|experienced|fluent)|"
    r"\bmy\b[^.]{0,50}\b(?:work|experience|background)\b[^.]{0,90}, not\b|\b(?:clear|honest|open|upfront) about (?:the|my|one|a)\b|"
    r"\b(?:main|biggest|only|real|one|honest) gaps?\b|\bgaps? (?:is|are|I)\b|\bmy gaps?\b|"
    r"\b(?:is|are|was|were|would be|will be|be) (?:still |quite |mostly )?new to me\b|\bnew (?:area|field|territory|domain) for me\b|"
    r"\b(?:shorter|less|fewer) (?:experience )?than (?:the|you|your|what)\b|\blimited experience\b|"
    r"\b(?:that|this|which|it)'s new to me\b|\bclose (?:that|this|the) gap\b|\bfalls? (?:a little |a bit |slightly )?short of\b|"
    r"\bI(?:'ve| have) worked (?:with|in|on)\b[^.]{0,80}, not\b|\bmy degrees? (?:is|are) not\b|, not full[- ]time\b|"
    r"\bnot (?:yet )?(?:worked|used|built|done) (?:with|in|on)\b|"
    r"\bmy (?:closest|nearest) (?:work|thing|experience|match|example)\b|\bthe (?:closest|nearest) (?:thing|work|experience)\b|"
    # German
    r"\bbisher (?:noch )?(?:nicht|kein\w*)\b|\bnoch (?:nicht|kein\w*)\b|"
    r"\b(?:habe|kenne|kann|besitze|bringe|verfüge|arbeite|spreche) ich\b[^.]{0,90}\b(?:nicht|kein\w*|nie|erst wenig)\b|"
    r"\bich (?:habe|kenne|kann|besitze|bringe|verfüge|arbeite)\b[^.]{0,90}\b(?:nicht|kein\w*|nie|erst wenig)\b|"
    r"\b(?:größte|einzige|wichtigste|meine) Lücken?\b|\bLücken? (?:ist|sind|sehe|habe|liegt)\b|\bLücken? gibt es\b|\b(?:neu für mich|Neuland)\b|"
    r"\bfehl(?:t|en) mir\b|\b(?:ist|sind|wäre|wären) (?:für mich |mir )(?:noch )?neu\b", re.I)
_NOT_ONLY = re.compile(r"\bnicht (?:nur|bloß)\b|\bnot (?:only|just)\b", re.I)

# The machine behind the letter: the ad was cut off, a job alert, "my profile says".
_MACHINE = re.compile(
    r"</?\w+>|\bad text\b|\b(?:ad|posting|listing)\b[^.]{0,20}\b(?:gives|gave|lists|names|contains|has|had)\b (?:me )?(?:only|just|few|little|no)\b|"
    r"\b(?:based|wrote|written|base)\b[^.]{0,30}\b(?:letter|application)\b[^.]{0,40}\b(?:title|role usually)\b|"
    r"\b(?:read|reading|went|going)\b[^.]{0,30}\b(?:from|by) (?:the|its) (?:job )?title\b|\b(?:ad|posting|listing|job description|description)\b[^.]{0,40}\b(?:short|cut|cuts|truncated|incomplete|"
    r"breaks off|ends|stops|does not (?:say|name|mention|list)|doesn't (?:say|name|mention|list))\b|"
    r"\b(?:go|going|read|goes) (?:only )?by the title\b|\bread the title\b|\bonly (?:saw|see|have) (?:part|the title|the first)\b|"
    r"\b(?:job|my|your|the|an) alert\b|\bbased on your alert\b|\bmy profile (?:says|states|shows|lists)\b|\bas an AI\b|"
    r"\b(?:Anzeigentext|Stellentext|Jobalarm|Job-Alert)\b|"
    r"\b(?:Anzeige|Ausschreibung|Stellenanzeige)\b[^.]{0,40}\b(?:kurz|gekürzt|abgeschnitten|unvollständig|bricht ab|endet|"
    r"nennt (?:kein|nicht))\w*", re.I)

# Doubts about the place, raised by the candidate.
_PLACE = re.compile(
    r"\b(?:talk|discuss|speak|clarify|ask)\b[^.]{0,50}\b(?:location|relocation|remote)\b|\bwhether (?:remote|I can|it is possible)\b|"
    r"\bhow the (?:role|job|location) (?:could|would) work\b|\blocation (?:is|would be) (?:the|a|my) (?:main|open|only)\b|\bwhile I (?:live|am based) in\b|"
    r"\b(?:über|bezüglich) (?:den|des) (?:Standorts?|Arbeitsorts?)\b", re.I)

_GERMAN_LEVEL = re.compile(r"\bGerman\b[^.]{0,60}\b(?:A1|A2|B1|basic|beginner|learning|improving)\b|"
                           r"\b(?:A1|A2|B1|learning|improving)\b[^.]{0,40}\bGerman\b|"
                           r"\bDeutsch\w*\b[^.]{0,60}\b(?:A1|A2|B1|lerne|verbessere)\b|\b(?:A1|A2|B1|lerne)\b[^.]{0,40}\bDeutsch", re.I)


def sentences(text: str) -> list[str]:
    """Sentences of a paragraph; 'M.Sc. Data Science' and 'GmbH & Co. KG' are not cut."""
    out: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        if out and (_ABBREVIATION.search(out[-1]) or part[:1].islower()):
            out[-1] += " " + part
        elif part:
            out.append(part)
    return out


def weakness(sentence: str, german_asked: bool = False) -> str:
    """'' or why this sentence works against the candidate."""
    if _MACHINE.search(sentence):
        return "talks about the ad text, an alert or the profile"
    if _LACKS.search(_NOT_ONLY.sub(" ", sentence)):
        return "says what the candidate has not done"
    if _PLACE.search(sentence):
        return "raises a doubt about the location"
    if not german_asked and _GERMAN_LEVEL.search(sentence):
        return "mentions the German level although the ad does not ask for German"
    return ""


def weak_sentences(paragraphs: list[str], german_asked: bool = False) -> list[tuple[str, str]]:
    """[(why, sentence)] for a whole letter."""
    found = [(weakness(s, german_asked), s) for p in paragraphs or [] for s in sentences(p)]
    return [f for f in found if f[0]]


def strip_weak(paragraphs: list[str], german_asked: bool = False, also=None) -> list[str]:
    """The letter without those sentences (also: another test, True = take the sentence out). A paragraph that had
    nothing else is left out."""
    out = []
    for p in paragraphs or []:
        kept = [s for s in sentences(p) if not weakness(s, german_asked) and not (also and also(s))]
        if kept:
            out.append(" ".join(kept))
    return out
