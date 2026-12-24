"""Replies to your applications: read your inbox (read-only) and update each job's status.

Rejection  -> status 'rejected'
Interview / assessment invitation -> status 'interview' (the interview prep pack is then made automatically)
Receipt confirmation / 'please complete your application' -> only a note

Only emails that clearly belong to one company you applied to are used: the company name must be in
the sender, the subject, or (for emails from application systems such as Greenhouse or Breezy) the text.
Nothing in your mailbox is changed, and nothing is ever sent.
"""
from __future__ import annotations

import email
import imaplib
import json
import logging
import re
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path

from .dedupe import normalize_company

log = logging.getLogger("jobhunter")

# "Unfortunately"/"leider" alone also appear in invitations ("unfortunately I am out on Friday"), so they
# only count when the email is not an invitation.
WEAK_REJECTION = re.compile(r"unfortunately|leider", re.I)
REJECTION = re.compile(
    r"regret to inform|not (?:be )?(?:moving|move|proceed(?:ing)?) forward|"
    r"(?:will|can) not (?:be )?proceed(?:ing)? with your application|not to (?:move|proceed) forward|"
    r"decided to (?:move forward|proceed|go ahead|continue) with other|more closely match(?:ed)? (?:by|with) other|"
    r"(?:other|another) candidates? (?:whose|who)|isn.t a (?:fit|match) at this time|not (?:a|the right) (?:fit|match)|"
    r"position has (?:already )?been filled|no longer (?:considering|available)|cannot offer you|"
    r"sorry to inform you|cannot consider your application|"
    r"(?:decided|chosen) to (?:pursue|proceed with|move forward with|go (?:ahead|forward) with|continue with) "
    r"(?:other |another )?(?:candidates?|applicants?)|"
    r"(?:won't|will not|unable to|not able to|not to|cannot|can't) (?:be )?(?:able to )?(?:mov(?:e|ing)|progress(?:ing)?|tak(?:e|ing)|"
    r"advanc(?:e|ing)|proceed(?:ing)?)\b[^.!?\n]{0,40}\b(?:next (?:stage|step|round)|forward|further|application)|"
    r"not (?:been )?(?:selected|shortlisted)|(?:role|position|vacancy) has (?:already |now )?been filled|"
    r"passt (?:leider )?nicht (?:zu|auf)|leider nicht zu unserem|leider passt [^.!?\n]{0,40}nicht|not (?:be )?invit(?:e|ing) you|"
    r"nicht (?:mit )?in die engere (?:aus)?wahl|keine möglichkeit sehen|absagen zu müssen|abzusagen|"
    r"absage(?![-\s]?(?:code|link|frist))|nicht (?:weiter |mehr )?ber(?:ü|ue)cksichtig|anderen? (?:kandidat|bewerber)|"
    r"(?:können|werden) (?:ihnen|dir|ihre bewerbung) (?:leider )?(?:keine|nicht)|"
    r"nicht (?:mit (?:dir|ihnen) )?(?:weiter )?fortzusetzen|nicht weiter (?:zu )?verfolgen|"
    r"(?:dich|sie|ihre bewerbung|deine bewerbung) nicht (?:weiter )?(?:berücksichtigen|einladen)|"
    r"(?:uns |sich )?(?:für|gegen) (?:eine[nr]?|andere) (?:andere[nr]? )?(?:kandidat|bewerber|person)|"
    r"\b(?:chose|chosen|selected|decided on|decided for|went with|hired) (?:someone else|another (?:person|candidate|applicant)|"
    r"other (?:candidates|applicants))|\bnicht (?:für [^.!?\n]{0,40} )?gereicht\b|"
    r"\bleider\b[^.!?\n]{0,80}\b(?:stelle|position|zusage|angebot|praktikum)\b[^.!?\n]{0,40}\bnicht (?:anbieten|geben|machen|besetzen)", re.I)
# These words of REJECTION also appear in real invitations ("parking is no longer available"): next to an invitation
# they are no 'no', you get a message to look at the email yourself.
WEAK_NO = re.compile(r"(?:other|another) candidates? (?:whose|who)|no longer available|cannot offer you|not (?:been )?(?:selected|shortlisted)|"
                     r"absage(?! erteilen)|(?:können|werden) (?:ihnen|dir|ihre bewerbung) (?:leider )?(?:keine|nicht)", re.I)
# Sentences with a "no" that is not about your application: travel costs, parking, post, "Zusage oder Absage"
HARMLESS_NO = re.compile(
    r"[^.!?:\n]*(?:(?:reise|fahrt|anreise|hotel|übernachtungs)kosten|travel (?:costs?|expenses)|\bparking\b|parkpl[aä]tz|"
    r"zusage oder (?:eine )?absage|absage oder (?:eine )?zusage|\babsage bitte|\bwie lange\b|\b(?:per|by) post\b|"
    r"(?:review|look|along with|compar)[^.!?:\n]*candidates? who\b|candidates? who (?:joined|takes?|took)\b|"
    r"not (?:selected|shortlisted) (?:applicants|candidates))[^.!?:\n]*[.!?]?", re.I)
# "Wir haben uns entschieden, ... nicht ...": nearly always a no, but not next to a clear invitation
DECIDED_NOT = re.compile(r"(?:entschieden|entschlossen)[^.!?\n]{0,120}\bnicht\b", re.I)
INTERVIEW = re.compile(
    # "we invite you to ..." only counts with a meeting or a test in the same sentence: receipts also "invite you to
    # continue your job search with us" (GSK) or "to create a profile"
    r"(?:invit(?:e|ed|ing) you|(?:you(?:'ve| have)? been|you're|you are) invited|invited)\s+(?:to|for)\b[^.!?\n]{0,80}?"
    r"\b(?:interview|call|chat|conversation|meeting|assessment|evaluation|test|challenge|questionnaire|case study|"
    r"session|round|gespräch)\b|"
    # every word below ends at a word boundary: 'typically' is not a 'call', a 'dataset' is not a 'date'
    r"complete (?:an?|your|the) (?:evaluation|assessment|test|challenge|questionnaire)\b|start (?:the |your )?evaluation\b|"
    r"invitation (?:to|for) (?:an? )?(?:interview|call|chat|assessment|evaluation)\b|"
    r"interview invitation|schedule (?:an? |your )?(?:interview|call|time|chat)\b|book (?:a|your) (?:time|slot|call)\b|"
    r"calendly\.com|\bcal\.com/|\b(?:first|next|technical|video|phone) (?:interview|call|round)\b|"
    r"\b(?:coding|technical|online) (?:assessment|challenge|test)\b|take[- ]home|case study|evaluation invite|"
    r"einladung zu|vorstellungsgespräch|kennenlerngespräch|kennenlernen möchten|nächste(?:n)? (?:schritt|runde)|"
    r"termin (?:vereinbaren|vorschlagen)", re.I)
RECEIVED = re.compile(
    r"thank(?:s| you) for (?:your |submitting your )?(?:application|applying)|confirmation that we received|(?:we have |we've )?received your application|"
    r"application (?:received|confirmation)|landed in our pipeline|vielen dank für (?:ihre|deine) bewerbung|"
    r"eingangsbestätigung|bewerbung (?:ist )?(?:bei uns )?eingegangen|danke für (?:ihre|deine) bewerbung|"
    r"(?:wir )?haben (?:ihre|deine) bewerbung[^.!?\n]{0,80}erhalten|"
    r"(?:cv|resume|résumé)(?:\s*/\s*\w+)? received|your (?:resume|cv|application) will be reviewed|"
    r"interest in a career (?:with|at)", re.I)
# Receipts often describe the hiring steps ("1. Kennenlernen 2. Interview 3. Case Study"): that is not an invitation.
# A receipt only counts as an interview when it really asks you to book / take the next step now.
STRONG_INVITE = re.compile(
    r"calendly|\bcal\.com|termin(?:vorschlag|e)?\b[^.!?\n]{0,60}(?:vereinbaren|buchen|auswählen|wählen)|"
    r"(?:book|pick|choose|select) (?:a|your) (?:time|slot|date)\b|schedule (?:a|an|your) (?:call|interview|meeting|chat)\b|"
    r"(?:möchten|würden|wollen) (?:dich|sie|ihnen|dir) (?:gerne |gern )?(?:zu |für )?(?:einem|einen|ein|einer) "
    r"(?:gespräch|interview|kennenlernen|telefonat|video)|(?:zu|zum) (?:einem |einer )?(?:kennenlernen|gespräch|interview|"
    r"vorstellungsgespräch)\w* einladen|(?:we(?:'d| would) like|we are pleased|happy) to invite you|"
    r"invite you (?:to|for) (?:an? |the )?(?:interview|call|chat|assessment|meeting)\b|"
    r"einladung (?:zum|zu einem|zu einer) (?:vorstellungs)?(?:gespräch|interview|kennenlernen)|"
    r"(?:complete|take|start) (?:the|your|an?) (?:assessment|test|challenge|evaluation)\b|"
    r"next step[^.!?\n]{0,60}\b(?:assessment|interview|call)\b", re.I)
# Only these change a job to "interview": the email asks YOU to meet, to pick a time or to take a test now. Everything
# else that sounds like an invitation is noted as "possible invitation, please check the email" (six receipts and
# newsletters had become "interviews" in one week).
_MEET = r"(?:interview|call|chat|conversation|meeting|assessment|evaluation|test|challenge|questionnaire|case study)\b"
CLEAR_INVITE = re.compile(
    r"calendly\.com|\bcal\.com/|termin(?:vorschlag|e)?\b[^.!?\n]{0,60}(?:vereinbaren|buchen|auswählen|wählen)|"
    r"wähle?n? (?:sie |dir |bitte )*(?:einen|deinen|ihren) (?:passenden )?termin|"
    r"(?:book|pick|choose|select) (?:a|your) (?:time|slot|date)\b|"
    r"please (?:schedule|book) (?:a|an|your) (?:call|interview|meeting|chat)\b|"
    r"(?:möchten|würden|wollen) (?:wir )?(?:dich|sie) [^.!?\n]{0,50}(?:gespräch|interview|kennenlernen|telefonat|call)\w*[^.!?\n]{0,30}einladen|"
    r"einladung (?:zum|zu einem|zu einer|zu deinem|zu ihrem) (?:\w+ )?(?:vorstellungs|bewerbungs|kennenlern)?(?:gespräch|interview|kennenlernen)|"
    r"(?:invit(?:e|ing) you|you(?:'ve| have)? been invited|you(?:'re| are) invited)\s+(?:to|for)\s+(?:complete |take |join |have )?"
    r"(?:an? |the |your |our )?(?:[\w-]+ ){0,3}" + _MEET + r"|"
    r"(?:please (?:complete|take|start)|(?:to|required:) complete|complete your) (?:(?:the|your|an?) )?(?:[\w-]+ ){0,2}"
    r"(?:assessment|test|challenge)\b", re.I)


_TREFFEN = r"(?:\w*gespräch\w*|\w*interview\w*|kennenlernen|\w*telefonat\w*|probearbeiten|\w*call|video\w*)"
# More ways recruiters really ask (German and English), all collected from an independent review on 24 Dec 2026.
ASKS_TO_MEET = re.compile(
    r"\bladen (?:wir )?(?:sie|dich)\b[^!?\n]{0,70}?" + _TREFFEN + r"|"
    r"\b(?:sie|dich) zu (?:einem|einer|unserem) (?:\w+ ){0,2}" + _TREFFEN + r" einzuladen|"
    r"\b(?:termineinladung|einladung zu[mr]?(?: einem| einer)?(?: \w+)? " + _TREFFEN + r")|"
    r"\b(?:möchten|würden) (?:wir )?(?:sie|dich|gerne mit ihnen|gerne mit dir|mit ihnen|mit dir)\b[^.!?\n]{0,60}"
    r"(?:kennenlernen|kennenzulernen|telefoninterview|gespräch führen|interview führen)|\bschlagen (?:wir )?[^.!?\n]{0,40}" + _TREFFEN + r"|"
    r"\bbitte (?:buchen|wählen|vereinbaren) sie\b[^.!?\n]{0,40}termin|\btermin (?:direkt )?(?:aussuchen|auswählen|buchen)\b|"
    r"\bwann (?:hätten|haben|hättest|hast|passt|passen|würde)\b[^.!?\n]{0,40}(?:zeit|ihnen|dir)\b[^.!\n]{0,40}\?|\bwann passt ihnen\b|"
    r"\b(?:hast du|haben sie|hätten sie|hättest du)\b[^.!?\n]{0,40}zeit für (?:ein|einen|eine)\b[^.!?\n]{0,30}" + _TREFFEN + r"|\bwelcher termin (?:ihnen|dir)\b[^.!?\n]{0,15}passt|"
    r"\bare you (?:free|available) (?:for|on|to (?:talk|speak|meet))\b|\b(?:let me know|share|send)\b[^.!?\n]{0,30}your availability\b|"
    r"\bwhen (?:are you available|would (?:suit|work for) you)\b|\b(?:which|what) (?:day|days|time|times)\b[^.!?\n]{0,20}"
    r"(?:suits?|works?)(?: for)? ?(?:you)?\?|\bdo you have time (?:for (?:a|an)|to (?:talk|speak|meet)|on|this|next)\b|"
    r"\b(?:we|i)(?:'d| would) (?:like|love) to (?:schedule|set up|arrange|speak (?:with|to)|talk (?:with|to)|get to know|meet)\b|"
    r"\b(?:have|having) (?:a|an) (?:\w+ ){0,2}(?:chat|call|conversation)\b|\bcan we (?:talk|speak|meet)\b|"
    r"\b(?:have|has been|is) scheduled\b[^.!?\n]{0,30}(?:interview|call)|\bscheduled your (?:interview|call)|"
    r"\bpasst (?:ihnen|dir)\b[^!?\n]{0,60}\?|\bterminvorschl(?:ag|äge)\b|"
    r"\b(?:use the link|link below)\b[^.!?\n]{0,40}(?:schedule|book) (?:your|an?) (?:interview|call)\b|"
    r"\bwould like to (?:get to know|speak with|talk to) you\b|\bfind a time that works\b|\bselect a (?:suitable )?time ?slot\b|\byour interview is (?:confirmed|scheduled)\b|"
    r"\binvite you (?:to|for) (?:an? |the )?(?:first |short |technical |video |phone |personal ){0,2}(?:interview|conversation|call|chat)\b|"
    r"\bcomplete the (?:\w+ )?(?:hackerrank|codility|coding|online|technical)\b[^.!?\n]{0,20}(?:test|assessment|challenge)|"
    r"\bhackerrank test\b", re.I)
# "In the next step we may invite you", "Bei positiver Prüfung ...", "Bei Fragen ... einen Termin vereinbaren"
_MAYBE_LATER = re.compile(r"[^.!?\n]*\b(?:we (?:may|might)|may be invited|will be invited|shortlisted|successful candidates|once "
                          r"(?:reviewed|we|your)|if your|passt (?:dein|ihr)|bei (?:positiver|erfolgreicher|fragen|rückfragen|interesse)|im falle|"
                          r"danach|anschließend|sofern|nach (?:positiver|erfolgreicher)|"
                          r"gegebenenfalls|ggf|eventuell|typically|usually)\b[^.!?\n]*[.!?]?|"
                          r"\bour (?:\w+ )?process:[^\n]*", re.I)
_IF_YOU_LIKE = re.compile(r"\b(?:if you(?:'re| are) (?:still )?interested|wenn (?:sie|du) (?:noch )?(?:möchten|möchtest|interesse ha\w+))\s*,", re.I)


# "Zuerst prüfen wir ..., dann laden wir Sie ein", "after the CV screening, we invite you", "bis wir Sie einladen": later,
# not now - but "after a careful review we would like to invite you" is now
LATER = re.compile(r"[^.!?\n]*(?:\bzuerst\b|\bbis wir\b|\bdann laden\b|\bafter (?:the|a|an|our)\b(?![^.!?\n]*(?:\blike\b|pleased|happy|"
                   r"delighted|glad)))[^.!?\n]*[.!?]?", re.I)
MAX_SENTENCE = 300


def _clean(text: str) -> str:
    """One sentence per line at most, without the harmless "no"s. Texts without full stops (job lists, menus) are cut into
    pieces: searching them as one long sentence took over a minute."""
    text = LINE_WRAP.sub(" ", (text or "").replace("’", "'"))
    text = re.sub(r"(\S{120})(?=\S)", r"\1 ", re.sub(r"[ \t]+", " ", text))
    text = re.sub(r"([^.!?\n]{%d,%d}) " % (MAX_SENTENCE - 130, MAX_SENTENCE), "\\1 \n", text)
    # a sentence with a clear "no" always stays ("after reviewing ... we decided to move forward with candidates who ...")
    return HARMLESS_NO.sub(lambda m: m.group(0) if _clear_no(m.group(0)) else " ", text)


def _clear_no(text: str) -> bool:
    return bool(REJECTION.search(WEAK_NO.sub(" ", text)))


def _now(text: str) -> str:
    """The email without conditions, process descriptions and newsletter lines: what it asks of you now."""
    text = IF_SENTENCE.sub(" ", _IF_YOU_LIKE.sub(" ", _clean(text)))
    text = _MAYBE_LATER.sub(" ", REVIEW_STEP.sub(" ", NOT_AN_INVITATION.sub(" ", text)))
    return LATER.sub(" ", text) if RECEIVED.search(text) else text


def _invites(calm: str) -> bool:
    calm = LATER.sub(" ", calm)
    return bool(CLEAR_INVITE.search(calm) or INVITES_YOU.search(calm))


def is_clear_invite(text: str) -> bool:
    """Only this changes a job to 'interview': the email asks YOU to meet, to pick a time or to take a test now, and
    has no bad news in it."""
    calm = _now(text)
    if not _invites(calm) or REJECTION.search(calm) or CANCELLED.search(calm):
        return False
    return not BAD_NEWS.search(calm) or bool(BOOK_NOW.search(calm))


def may_be_invite(text: str) -> bool:
    """Sounds like a request to meet: you get a message to look at the email, the status stays."""
    return bool(ASKS_TO_MEET.search(_now(text)))


# "Wir laden Sie zu einem Gespräch am 12.01. ein", "Einladung zum Telefoninterview", "Your interview is confirmed"
INVITES_YOU = re.compile(
    r"\bladen (?:wir )?(?:sie|dich)\b[^!?\n]{0,60}?(?:\w*gespräch\w*|\w*interview\w*|kennenlernen)[^!?\n]{0,50}\bein\b|"
    r"\beinladung zu[mr]?(?: einem| einer)?(?: \w+)? (?:\w*gespräch|\w*interview)\b|"
    r"\bsie zu (?:einem|einer) (?:\w+ )?(?:\w*gespräch|\w*interview) einzuladen|"
    r"\byour interview (?:is|has been) (?:confirmed|scheduled)\b|\bscheduled your interview\b", re.I)
BAD_NEWS = re.compile(r"\bleider\b|unfortunately|\babsage|\babsagen\b|not (?:be )?invit|nicht ein(?:zu)?laden", re.I)
CANCELLED = re.compile(r"\bcancell?ed\b|\babgesagt\b|\bentfällt\b|\bstorniert\b", re.I)
BOOK_NOW = re.compile(r"calendly\.com|\bcal\.com/|(?:book|pick|choose|select) (?:a|your) (?:time|slot|date)\b", re.I)


ASSESSMENT = re.compile(r"assessment|evaluation|\btest\b|challenge|questionnaire|fragebogen|case study|take[- ]home", re.I)
INCOMPLETE = re.compile(
    r"vervollständigen sie ihre bewerbung|schicken sie ihre bewerbung|complete your application|"
    r"finish your application|your application is (?:not|in)complete", re.I)

# Emails from application systems name the company in the text rather than the sender.
ATS_SENDERS = re.compile(r"greenhouse|lever\.co|ashbyhq|smartrecruiters|personio|breezy|workday|myworkday|"
                         r"join\.com|recruitee|softgarden|successfactors|teamtailor|workable|jobvite|"
                         r"icims|bamboohr|taleo|tendent|hirehive|dvinci|rexx|onlyfy|prescreen", re.I)
# Job boards and newsletters: their emails are about new jobs, never about your application.
NOT_A_REPLY = re.compile(r"jobalert|job-alert|jobagent|jobmail|jobs-noreply@linkedin|linkedin\.com|stepstone|indeed|"
                         r"xing\.com|glassdoor|jobvector|kimeta|yourfirm|jobware|goodjobs|interamt|joblift|"
                         r"arbeitnow|germantechjobs|naukri|foundit|monsterindia|absolventa|unstop|empfehlungsbund|jobrapido|talentglade|nextraise|newsletter|crio\.in|connect\.in|"
                         r"familienunternehmen|entrepreneursclub", re.I)
GENERIC_WORDS = {"data", "the", "group", "jobs", "digital", "tech", "solutions", "services", "global", "and",
                 "consulting", "company", "systems", "software", "labs", "formerly"}
PLACE = re.compile(r"(?:berlin|hamburg|munich|münchen|frankfurt|cologne|köln|stuttgart|düsseldorf|mannheim|leipzig|remote|"
                   r"gerolstein|nürnberg|hannover|bremen|dresden|bonn|essen|dortmund|india|germany|deutschland)\b", re.I)
STEP = {"applied": 0, "interview": 1, "rejected": 2, "offer": 3}


# "we would gladly invite you to become part of our pool of experts" is not an interview (Constaff)
# ... and neither is "we invite you to follow us on LinkedIn or TikTok" at the end of a holiday notice (flaconi)
NOT_AN_INVITATION = re.compile(r"[^.!?\n]*(?:(?:talent|expert|candidate|bewerber|kandidaten)[- ]?pool|pool of "
                               r"(?:experts|talents?|candidates)|feedback portal|newsletter|follow us|folge(?:n)? (?:sie )?uns|"
                               r"uns (?:auf [\w ]{2,20} )?(?:zu )?folgen|"
                               r"(?:careers?|karriere)[- ]?(?:page|site|seite|website)|job alerts?)[^.!?\n]*[.!?]?", re.I)


# "If you don't hear from us within 4 weeks, ... nicht weiter berücksichtigt" is not a rejection (GENO Broker)
IF_SENTENCE = re.compile(r"(?:^|(?<=[.!?\n]))\s*(?:sollte[n]?|falls|wenn|if|should)\b[^.!?\n]*[.!?]?", re.I)
# "Im nächsten Schritt werden wir Ihre Unterlagen prüfen" is a receipt, not an interview (GOLDBECK)
REVIEW_STEP = re.compile(r"[^.!?\n]*(?:nächsten? schritt|next steps?)[^.!?\n]*(?:prüfen|sichten|review|melden|"
                         r"zukommen|get back|contact you|reach out|look at)[^.!?\n]*[.!?]?", re.I)


# Newsletters and career tips from a recruiter you applied through ("Sichern Sie sich ein Vorstellungsgespräch",
# Michael Page) talk about interviews without inviting you to one.
BULK_BODY = re.compile(r"\babmelden\b|\bunsubscribe\b|newsletter abbestellen|nicht korrekt angezeigt|"
                       r"view (?:this email |it )?in (?:your )?browser|im browser (?:öffnen|ansehen|anzeigen)", re.I)


LINE_WRAP = re.compile(r"(?<=[a-zäöüß,])\r?\n(?=[a-zäöüß])")      # plain-text emails break lines inside a sentence
DELAY = re.compile(r"verzöger|dauert (?:noch|etwas|länger)|\bdelay", re.I)       # "leider verzögert sich der Prozess"


def is_bulk(headers, body: str) -> bool:
    """A mass mailing: it has an unsubscribe header or link. `headers` is the email (or any mapping)."""
    if headers.get("List-Unsubscribe") or str(headers.get("Precedence") or "").strip().lower() in ("bulk", "list"):
        return True
    return bool(BULK_BODY.search(body or ""))


def classify(text: str, bulk: bool = False) -> str:
    """'rejected', 'interview', 'received', 'incomplete' or ''. A rejection wins over everything else.
    bulk: the email is a mass mailing - only a clear request to book or take the next step counts as an invitation."""
    original = text or ""
    text = IF_SENTENCE.sub(" ", _clean(original))
    invites = _invites(_now(original))
    calm = REVIEW_STEP.sub(" ", NOT_AN_INVITATION.sub(" ", text))
    if RECEIVED.search(text):
        calm = LATER.sub(" ", calm)
    if REJECTION.search(text):
        # a weak "no" next to an invitation: a person has to look at it
        return "interview" if invites and not _clear_no(text) else "rejected"
    if DECIDED_NOT.search(text) and not invites:
        return "rejected"
    if invites or STRONG_INVITE.search(calm) or (not bulk and (may_be_invite(original) or (INTERVIEW.search(calm) and not RECEIVED.search(text)))):
        return "interview"
    # a receipt confirmation often explains what happens to those who "unfortunately" don't go on (Sandvik)
    if WEAK_REJECTION.search(text) and not DELAY.search(text) and re.search(r"application|bewerbung|position|stelle|role", text, re.I) \
            and not RECEIVED.search(text):
        return "rejected"
    if INCOMPLETE.search(text):
        return "incomplete"
    if RECEIVED.search(text):
        return "received"
    return ""


# Words of a job title. Jobs from alert emails are stored as 'Data Engineer (Franklin Fitch)': a name made only of
# these words is the role, not the company, and must never be used to match an email (any firm's 'AI & Data
# Engineer' email would hit it).
ROLE_WORDS = {"data", "analyst", "analytics", "engineer", "engineering", "scientist", "science", "developer",
              "manager", "consultant", "specialist", "architect", "associate", "intern", "trainee", "werkstudent",
              "working", "student", "junior", "senior", "lead", "principal", "business", "intelligence", "bi", "ai",
              "ml", "machine", "learning", "software", "product", "pricing", "forecasting", "controller", "controlling",
              "analytiker", "entwickler", "berater", "referent", "sachbearbeiter", "mitarbeiter", "and", "of", "in",
              "m", "w", "d", "f", "x", "mwd", "fmd", "mfd", "all", "genders", "gn", "div"}


def _is_role(name: str) -> bool:
    words = re.findall(r"[a-zäöüß]+", name.lower())
    return bool(words) and all(w in ROLE_WORDS for w in words)


HIRING = re.compile(r"^\s*(?P<company>.+?) is hiring (?:for )?an? .+? role\b", re.I)      # title of old LinkedIn alerts
# "no-reply@sumup.com", "do_not_reply@successfactors.eu": never the company "Reply"
ROBOT = re.compile(r"\b(?:do[-_. ]?not|no)[-_. ]?(?:reply|respond|antworten)(?:[-_. ]?(?:to|application|career|jobs?))?|"
                   r"\breply to\b|\bnot reply\b", re.I)
SAME_ROLE = re.compile(r"[^a-z0-9äöüß+#]+")


def company_names(company: str, title: str = "") -> list[str]:
    """Every full name a stored company can have in an email, without legal forms:
    'Almetra (formerly Deltia)' -> ['almetra', 'deltia'];  'Hamburger Containerboard – Prinzhorn Group' -> both parts;
    a role stored as the company ('Data Engineer (Franklin Fitch)', or the name only in the title 'Hays is hiring for a
    ... role') gives the real company, never the role."""
    raw = re.sub(r"^(?:at|bei)\s+(.+?)(?:\s+in)?$", r"\1", (company or "").strip(), flags=re.I).lower()
    inside = [x for part in re.findall(r"\(([^)]*)\)", raw) for x in re.split(r"[,/]", part)]
    outer = re.sub(r"\([^)]*\)", " ", raw) if inside else raw
    parts = [outer, *(p for p in re.split(r"\s[–|-]\s", outer)[1:] if not PLACE.match(p.strip())),
             re.split(r"\s[–|-]\s", outer)[0], *inside]
    hiring = HIRING.search(title or "")
    if hiring:                                         # then the company field holds the role
        real = hiring.group("company").lower()
        parts = [re.sub(r"\([^)]*\)", " ", real), *re.split(r"\s[–|-]\s", re.sub(r"\([^)]*\)", " ", real)),
                 *re.findall(r"\(([^)]*)\)", real)]
    names = []
    for part in parts:
        name = re.sub(r"^formerly\s+|\s+formerly$", "", normalize_company(part)).strip()
        if len(name) >= 2 and not _is_role(name) and name not in GENERIC_WORDS:
            names.append(name)
    return list(dict.fromkeys(names))


def company_keys(company: str, first_words: bool = True) -> list[str]:
    """The full names, and (first_words) the first word of each: 'Trade Republic' -> ['trade republic', 'trade']."""
    keys = []
    for name in company_names(company):
        if len(name) >= 3:
            keys.append(name)
        first = name.split()[0]
        if first_words and len(first) >= 5 and first not in GENERIC_WORDS and first not in ROLE_WORDS and first not in keys:
            keys.append(first)
    return list(dict.fromkeys(k for k in keys if k not in GENERIC_WORDS))


def _word(text: str, key: str) -> bool:
    return re.search(rf"(?<![a-z0-9äöüß]){re.escape(key)}(?![a-z0-9äöüß])", text) is not None


# Words that start many company names or are names of people: alone they say nothing about the company.
COMMON_FIRST = set("""deutsche deutscher deutsches berliner hamburger münchner frankfurter american european global international
first next united general national royal swiss michael robert peter thomas martin otto lisa anna north south west smart digital
future health energy engineering media trade team page data new open best""".split())
ROLE_NOUN = r"(?:analyst\w*|analytiker\w*|datenanalyst\w*|engineer(?:s|in|innen)?|ingenieur\w*|scientist\w*|developer\w*|entwickler\w*|" \
            r"consultant\w*|berater\w*|controller\w*|manager\w*|architect\w*|administrator\w*|specialist\w*|spezialist\w*|trainee\w*|" \
            r"referent\w*|expert\w*)"
_SAME_NOUN = (("analyst", "analytiker", "datenanalyst"), ("engineer", "ingenieur"), ("developer", "entwickler"),
              ("consultant", "berater"), ("specialist", "spezialist"))
_NEAR = r"(?:at|an|bei|bei der|bei dem|with|from|to|by|von|joining|joined|in der|@)"
_AFFIX = r"(?:get|join|team|career|careers|jobs|my)?{}(?:group|gruppe|jobs|careers?|hr|ag|gmbh|online|media|medien|holding|tech|hiring|" \
         r"talent|recruiting|deutschland|germany|de|ai|io|app|inc)?"
_NOISE = set("""hiring team recruiting recruitment talent acquisition careers career karriere hr human resources jobs job bewerbung
bewerbungen personal personalabteilung via the from at your dein deine ihr ihre people culture opportunities postfach feedback
mein meine application applications mail info service softgarden""".split())
RECRUITERS = re.compile(r"\b(?:hays|michael page|page personnel|franklin fitch|randstad|adecco|robert half|manpower|gulp|brunel|akkodis|"
                        r"computer futures|harvey nash|darwin recruitment|amadeus fire|dis ag|ferchau|univativ|talentrabbit)\b", re.I)


def _spelled(name: str) -> set[str]:
    """How a name appears in an address: 'müller' -> 'müller', 'mueller', 'muller'."""
    n = name.replace(" ", "")
    return {n, n.translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})),
            n.translate(str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "s"}))}


def _from_company(address: str, names: list[str]) -> bool:
    """Does the email address belong to this company? 'careers@getmoss.com', 'x@mail.orange-engineering.de'; at an
    application system the name stands before the @: 'gsk@myworkday.com' (and the system itself is not the sender)."""
    for local, domain in re.findall(r"([^\s<>@]*)@([^\s<>@]+)", address):
        if ATS_SENDERS.search(domain):
            own = [label for label in domain.split(".")[:-2] if not ATS_SENDERS.search(label)]     # ablefy.breezy-mail.com
            if any(_word(_flat(" ".join([local, *own])), n) for n in names):
                return True
            continue
        labels = domain.split(".")[:-1] or [domain]
        tokens = {t for label in labels for t in (label, label.replace("-", ""), *label.split("-"))}
        for n in names:
            if any(re.fullmatch(_AFFIX.format(re.escape(v)), t) for v in _spelled(n) for t in tokens):
                return True
            words = [w for w in n.split() if len(w) >= 5 and not PLACE.fullmatch(w) and w not in COMMON_FIRST and w not in GENERIC_WORDS and w not in ROLE_WORDS]
            if " " in n and any(v in tokens for w in words for v in _spelled(w)):       # 'Robert Bosch' at bosch.com
                return True
    return False


def _job_board(sender: str, jobs: list[dict]) -> bool:
    """A job board or newsletter, never an answer. But some employers answer from their own job-alert address
    (recruiting@jobalerts-de.pwc.com): that counts as the employer if you applied there."""
    if not NOT_A_REPLY.search(sender):
        return False
    rest = re.sub(r"job-?alerts?", "", sender, flags=re.I)
    if rest == sender or NOT_A_REPLY.search(rest):
        return True
    address = parseaddr(sender)[1].lower()
    return not any(_from_company(address, company_names(j["company"], j.get("title") or "")) for j in jobs)


def _said(text: str, name: str) -> bool:
    """A one-word name in running text only counts as a company after 'at', 'bei', 'to' ... ('Thank you for applying to
    Amazon', not 'SAP Consultant' or 'next steps')."""
    return re.search(rf"\b{_NEAR} (?:the |der |dem )?{re.escape(name)}(?![a-z0-9äöüß])(?! (?:\w+ ){{0,2}}{ROLE_NOUN}\b)", text) is not None


def _named_in(display: str, subject: str, names: list[str]) -> bool:
    shown = " ".join(w for w in normalize_company(display).split() if w not in _NOISE)
    raw, flat = (subject or "").lower(), _flat(subject)
    for n in names:
        if " " in n:
            if _word(_flat(display), n) or _word(flat, n):
                return True
        elif shown == n or _said(flat, n) or _word(flat, f"your {n} application") or \
                re.match(rf"\s*{re.escape(n)}\b(?:\s*(?:gmbh|inc|ag|se))?\.?\s*[|:–-]", raw) or \
                re.match(rf"{re.escape(n)} (?:job )?(?:application|bewerbung|hiring|careers?)\b", flat):
            return True
    return False


def _nouns(text: str) -> set[str]:
    found = {re.sub(r"(?:in|innen|en|s)$", "", w) for w in re.findall(rf"\b{ROLE_NOUN}\b", text)}
    for group in _SAME_NOUN:
        if any(w.startswith(g) or w.endswith(g) for w in found for g in group):
            found.add(group[0])
    return found


def _flat(text: str) -> str:
    return " ".join(SAME_ROLE.sub(" ", (text or "").lower()).split())


def role_key(title: str) -> str:
    """'Data Analyst - Advanced Analytics & AI (m/f/d)' -> 'data analyst advanced analytics ai'."""
    from .dedupe import GENDER_TAGS
    m = re.search(r"is hiring (?:for )?an? (.+?) role\b", title or "", re.I)
    title = re.sub(r"^\s*#?[\w/]*\d[\w/]*\s*[-–:]\s+", "", m.group(1) if m else (title or ""))      # '836/B - Data Analyst'
    return _flat(GENDER_TAGS.sub(" ", title))


def match_job(sender: str, subject: str, body: str, jobs: list[dict], day: str = "") -> dict | None:
    """The one applied job this email is about, or None if unclear (a wrong booking is worse than none).
    day: the date of the email (YYYY-MM-DD); a job you applied to later cannot be meant."""
    sender = ROBOT.sub(" ", (sender or "").lower())
    display = re.sub(r"[^\s<>]*@[^\s<>]*|[<>\"]", " ", sender)
    subject = ROBOT.sub(" ", subject or "")
    text = _flat((body or "")[:3000])
    about = f" {_flat(subject)} {text} "
    asked = _nouns(_flat(subject))                      # the kind of role the subject names
    found = []
    for j in jobs:
        if day and _later((j.get("applied_at") or "")[:10], day):
            continue
        names = company_names(j["company"], j.get("title") or "")
        firsts = [n.split()[0] for n in names if " " in n]
        firsts = [f for f in firsts if f not in GENERIC_WORDS and f not in ROLE_WORDS and f not in COMMON_FIRST
                  and not PLACE.fullmatch(f)
                  and (len(f) >= 5 or (len(f) >= 3 and re.search(rf"\b{re.escape(f.upper())}\b", j["company"])))]  # KWS SAAT
        role = role_key(j.get("title") or "")
        named = len(role) >= 8 and f" {role} " in about
        if not named and asked and not (asked & _nouns(role)):
            continue                                    # 'Absage: Controller' is not about your Data Engineer application
        if _from_company(sender, names) or _named_in(display, subject, names):
            score = 3
        elif (named or ATS_SENDERS.search(sender)) and any(_word(text, n) if " " in n else _said(text, n) for n in names):
            score = 2                                   # in the text only a full name counts, never its first word
        elif any(_said(_flat(subject), f) for f in firsts):
            score = 1
        else:
            continue
        found.append((score, len(role) if named else 0, names, j))
    if not found:
        return None
    best = [f for f in found if f[0] == max(x[0] for x in found)]
    if not _one_company(best):
        best = [f for f in best if f[1]]                # two companies: the one whose job title is in the email
        if not best or not _one_company(best):
            return None
    if any(f[1] for f in best):                         # several roles at one company: the one named in the email, and of
        best = [f for f in best if f[1] == max(x[1] for x in best)]     # 'Data Analyst' / 'Senior Data Analyst' the longer
    elif len({role_key(f[3].get("title") or "") for f in best}) > 1:    # ... or nearly ('Associate DTDS')
        def share(f):
            words = set(role_key(f[3].get("title") or "").split())
            return sum(_word(about, w) for w in words) / max(1, len(words))
        top = max(share(f) for f in best)
        if not top:
            return None                                 # nothing says which of your applications there
        best = [f for f in best if share(f) == top]
    here = [f for f in best if f[3].get("location") and _word(text, _flat(f[3]["location"].split(",")[0]) or "-")]
    hits = sorted((f[3] for f in here or best), key=lambda j: j.get("applied_at") or "", reverse=True)
    return next((j for j in hits if j.get("status") in ("applied", "interview")), hits[0])


def _later(applied: str, day: str) -> bool:
    """Applied more than 3 days after the email came (an application is sometimes recorded a day or two late)."""
    try:
        return date.fromisoformat(applied) > date.fromisoformat(day) + timedelta(days=3)
    except ValueError:
        return False


def _one_company(found: list) -> bool:
    """'Finanz Informatik' and 'Finanz Informatik - Frankfurt am Main' are one company."""
    first = found[0][2]
    return all(any(a == b or a.startswith(b + " ") or b.startswith(a + " ") for a in first for b in f[2]) for f in found)


def same_application(job: dict, jobs: list[dict]) -> list[dict]:
    """Copies of this application in the list (same company, same title, same town, from another site): one 'no' closes
    all of them. Never at a recruiter (each entry is another client), never a job that already moved on."""
    if RECRUITERS.search(job.get("company") or ""):
        return []
    def base(j):
        names = company_names(re.split(r"\s[–|-]\s", j.get("company") or "")[0], j.get("title") or "")
        return names[0] if names else ""
    def town(j):
        return _flat((j.get("location") or "").split(",")[0])
    name, role = base(job), role_key(job.get("title") or "")
    return [j for j in jobs if j is not job and name and role and j.get("status") == "applied"
            and base(j) == name and role_key(j.get("title") or "") == role
            and (not town(j) or not town(job) or town(j) in town(job) or town(job) in town(j))]


def apply_reply(store, job: dict, kind: str, subject: str, day: str) -> str:
    """Update the job for one reply. Returns what changed ('' if nothing)."""
    note = {"rejected": "rejection", "interview": "INTERVIEW invitation", "received": "application received",
            "maybe": "possible invitation, please check the email",
            "incomplete": "the company says your application is NOT complete - check it"}[kind]
    if kind == "interview" and ASSESSMENT.search(subject) and not re.search(r"interview|gespräch|kennenlernen", subject, re.I):
        note = "ASSESSMENT to do"                       # a test to take is the next step, but not an interview call
    line = f"[{day}] {note}: {subject[:80]}"
    notes = job.get("notes") or ""
    if line in notes:
        return ""
    values = {"notes": (notes + "\n" + line).strip()}
    status = job["status"]
    if kind in ("rejected", "interview") and STEP.get(kind, 0) > STEP.get(status, 0) and status != "offer":
        values["status"] = kind
    elif kind == "interview" and status == "rejected":
        # invited after the "rejection": that email was misread (e.g. a receipt that explains rejections)
        rejected_on = re.findall(r"\[(\d{4}-\d{2}-\d{2})\] rejection:", notes)
        if rejected_on and day >= max(rejected_on):
            values["status"] = "interview"
    store.update(job["uid"], **values)
    job.update(values)
    return values.get("status", "note")


def _decode(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _text(msg) -> str:
    plain, html = "", ""
    for part in msg.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        payload = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
        if kind == "text/plain" and not plain:
            plain = payload
        elif kind == "text/html" and not html:
            html = payload
    if plain:
        return plain
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|script).*?</\1>", " ", html)))


RULES_VERSION = 8          # raise when the rules above change: emails read before are then read again


def _load_seen(path: Path) -> set:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict) and data.get("version") == RULES_VERSION:
        return set(data.get("ids") or [])
    return set()


def check_replies(store, address: str, app_password: str, cfg: dict, seen_file: Path,
                  skip_senders: list[str] = ()) -> list[str]:
    """Read recent emails and update applied jobs. Returns one line per change."""
    if not (address and app_password) or not cfg.get("enabled", True):
        return []
    # rejected jobs too: an email about one of them must find it, and not be booked on another job by a chance word
    jobs = [j for j in store.list(limit=100_000) if j["status"] in ("applied", "interview", "rejected")]
    if not jobs:
        return []
    seen = _load_seen(seen_file)
    since = (datetime.now() - timedelta(days=int(cfg.get("days_back", 14)))).strftime("%d-%b-%Y")
    skip = [s.lower() for s in skip_senders] + [address.lower()]
    changes: list[str] = []
    with imaplib.IMAP4_SSL(cfg.get("imap_host", "imap.gmail.com")) as imap:
        imap.login(address, app_password)
        imap.select(cfg.get("folder", "INBOX"), readonly=True)          # read-only: nothing is changed
        status, data = imap.search(None, "SINCE", since)
        nums = data[0].split() if status == "OK" else []
        heads = {}
        if nums:                                                          # all headers in one request
            _, fetched = imap.fetch(b",".join(nums), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            for item in fetched:
                if isinstance(item, tuple):
                    heads[item[0].split()[0]] = email.message_from_bytes(item[1])
        for num in nums:
            head = heads.get(num)
            if head is None:
                continue
            msg_id = (head.get("Message-ID") or "").strip()
            sender = _decode(head.get("From", ""))
            if msg_id in seen or any(s in sender.lower() for s in skip) or _job_board(sender, jobs):
                continue
            subject = " ".join(_decode(head.get("Subject", "")).split())
            _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(msg_data[0][1])
            body = _text(msg)
            kind = classify(f"{subject}\n{body[:4000]}", bulk=is_bulk(msg, body))
            if kind == "interview" and not is_clear_invite(f"{subject}\n{body[:4000]}"):
                kind = "maybe"                         # noted, and you are told; the status stays
            if not kind:
                seen.add(msg_id)                       # not about an application: never read again
                continue
            try:
                day = email.utils.parsedate_to_datetime(head.get("Date")).date().isoformat()
            except (TypeError, ValueError):
                day = date.today().isoformat()
            job = match_job(f"{sender} {parseaddr(sender)[1]}", subject, body, jobs, day)
            if not job:
                continue                               # maybe a job you mark 'applied' later: look again next time
            seen.add(msg_id)
            for j in [job, *(same_application(job, jobs) if kind == "rejected" else [])]:
                if _later((j.get("applied_at") or "")[:10], day):
                    continue
                changed = apply_reply(store, j, kind, subject, day)
                if changed:
                    changes.append(f"{j['company']} - {j['title']}: {changed} ({subject[:60]})")
    try:
        seen_file.write_text(json.dumps({"version": RULES_VERSION, "ids": sorted(seen)[-5000:]}), encoding="utf-8")
    except OSError:
        pass
    for line in changes:
        log.info("Inbox: %s", line)
    return changes
