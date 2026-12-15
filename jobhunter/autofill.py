"""Open a job's application form in a real browser window and fill in what we know.

SAFETY: this module never clicks Submit / Apply / Send. It fills fields, uploads your CV and
cover letter, highlights the submit button, lists anything it could not answer, and then waits
for YOU to review and submit (or close the window). Run it on your own computer, not on a server.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .style import STYLE_RULES, tidy

log = logging.getLogger("jobhunter")

# (label regex, key in the value map). First match wins, so order matters.
FIELD_RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), k) for p, k in [
    (r"\bfirst\s*name|vorname|given name", "first_name"),
    (r"\blast\s*name|nachname|surname|family name", "last_name"),
    (r"^\s*(full\s*)?name\s*\*?\s*$|^\s*your name|vollständiger name", "full_name"),
    (r"e-?mail", "email"),
    (r"phone|telefon|mobile|handy", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"xing", "xing"),
    (r"website|portfolio|personal (site|url)", "github"),
    (r"salutation|anrede|^\s*title\s*\*?\s*$", "salutation"),
    (r"\bgender\b|geschlecht", "gender"),
    (r"date of birth|birth ?date|birthday|geburtsdatum", "date_of_birth"),
    (r"nationality|citizenship|staatsangehörigkeit|staatsangehoerigkeit", "nationality"),
    (r"postal|zip|postleitzahl|\bplz\b", "postal_code"),
    (r"street|straße|strasse|address line|^\s*(home |postal |mailing )?address|anschrift|adresse", "street"),
    (r"\bcountry\b|\bland\b", "country"),
    (r"driv(er.?s|ing) licen[cs]e|führerschein|fuehrerschein", "driving_licence"),
    (r"job ?title|position title|current (title|position|role)|aktuelle position|jobtitel", "current_title"),
    (r"current (company|employer)|aktueller arbeitgeber", "current_company"),
    (r"salary|gehalt|compensation expectation", "salary_expectation"),
    (r"start date|notice period|kündigungsfrist|eintritt|earliest|availability|available (from|to start)|"
     r"verfügbar|starttermin|when (can|could|would) you (like to )?start|(would|could) you like to start|"
     r"which month .*start|month .*(to )?start|start(ing)? month", "earliest_start_date"),
    (r"residence permit|residence title|aufenthalt|visa (status|type)|immigration status|permit type", "residence_permit"),
    (r"sponsor|visa", "requires_sponsorship"),
    (r"authori[sz]ed|work permit|right to work|eligible to work|arbeitserlaubnis|arbeitsgenehmigung", "work_authorization"),
    (r"how did you (hear|find)|wie sind sie|wie hast du|where did you|referral source|\bsource\b", "how_did_you_hear"),
    (r"applied .*before|previously applied|bereits beworben|worked (here|for us)|previously (employed|worked)", "applied_before"),
    (r"\breferr|know (anyone|someone)|empfohlen|empfehlung", "referred"),
    (r"non-?compete|wettbewerbsverbot|restrictive covenant", "non_compete"),
    (r"relocat|umzug|umziehen", "relocation_answer"),
    (r"(work|be|come|commute) (from|in|at|into|to) (the |our |an )?(\w+ )?office|in[- ]office|in[- ]person|"
     r"days? (a|per|each|every) week|\bbüro\b|vor ort|präsenz", "office_days"),
    (r"remote|hybrid|on-?site|work(ing)? model|arbeitsmodell|home ?office", "work_model"),
    (r"full[- ]?time|part[- ]?time|vollzeit|teilzeit|employment type|working hours|wochenstunden", "employment_type"),
    (r"contract type|vertragsart|befrist|permanent|fixed[- ]term|freelance", "contract_type"),
    (r"travel|reise", "travel"),
    (r"graduat|abschlussdatum|completion date|expected (completion|degree)", "graduation_date"),
    (r"\bgpa\b|cgpa|\bgrade\b|abschlussnote|durchschnittsnote|\bnote\b(?!s)", "degree_grade"),
    (r"highest (degree|level of education|education)|höchster (bildungs)?abschluss|education level|degree", "highest_degree"),
    (r"university|universität|hochschule|school|institution", "university"),
    (r"german|deutsch", "german_level"),
    (r"english|englisch", "english_level"),
    (r"\bcity\b|wohnort|\bort\b", "city"),
    (r"\blocation\b|where (are you|do you) (based|located|live)|current residence|standort", "location"),
    (r"cover letter|anschreiben|motivation", "cover_letter_text"),
]]

# "How many years of experience do you have with SQL?" -> answers.years_sql
TOOL_YEARS = ["power bi", "postgres", "airflow", "tableau", "python", "docker", "kubernetes", "kafka",
              "google cloud", "gcp", "sql", "dbt"]
YEARS_Q = re.compile(r"\byears?\b|\bjahre", re.I)
EXPERIENCE_Q = re.compile(r"experience|erfahrung|berufserfahrung", re.I)


# Open questions answered from the tailored cover letter (or by Claude, if an API key is set).
QUESTION_RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), k) for p, k in [
    (r"why (are )?you (a |the )?(good|right|best|ideal|great|strong)|why should we|what makes you|good fit|right fit|suitable|qualif|strength|stand out|"
     r"relevant experience|experience (with|in)|tell us about a (project|time)|describe .*(project|experience)",
     "why_you"),
    (r"why .*(join|us\b|company|apply|this (role|position|job)|interested)|motivat|warum|"
     r"interest(ed)? in (this|the|our|joining)|what (excites|attracts) you", "why_us"),
    (r"about (yourself|you)\b|introduce yourself|über (dich|sie|mich)|short summary|who are you", "about_you"),
]]

SENSITIVE = re.compile(r"gender|geschlecht|pronoun|race|ethnic|disab|behinder|veteran|sexual|orientation|"
                       r"religio|marital|age\b|date of birth|geburtsdatum|nationality|citizenship|staatsangeh", re.I)
PREFER_NOT = re.compile(r"prefer not|decline|don.t wish|do not wish|not to (say|answer|disclose)|keine angabe|"
                        r"möchte (ich )?nicht", re.I)
AFFIRMATIVE = {"work_model", "office_days", "relocation_answer", "travel", "employment_type", "contract_type",
               "work_authorization", "english_level"}
YES = re.compile(r"^\s*(yes|ja|y)\b", re.I)
NO = re.compile(r"^\s*(no|nein|n)\b", re.I)
PLACEHOLDER = re.compile(r"^\s*(select|choose|please|bitte|--|—|-|\.\.\.)|^\s*$", re.I)


def _safe_info(el, timeout: int = 4000):
    """Label/visibility of one form field. Returns None when the field disappears or changes while the
    page is still loading (forms rebuild themselves), so one odd field never stops the whole fill."""
    try:
        return el.evaluate(LABEL_JS, timeout=timeout)
    except Exception as exc:                     # Playwright errors: detached element, context destroyed, timeout
        log.debug("Skipped a form field: %s", str(exc).splitlines()[0][:120])
        return None


def choose_option(label: str, options: list[str], values: dict[str, str]) -> str:
    """Pick the option to select for a dropdown / radio question, or '' to leave it to the person."""
    real = [o for o in options if not PLACEHOLDER.match(o)]
    if not real:
        return ""
    key, value = match_field(label, values)
    shared = key in ("nationality", "date_of_birth", "salutation", "gender") and value  # the person chose to share these
    if SENSITIVE.search(label) and not shared:
        return next((o for o in real if PREFER_NOT.search(o)), "")
    if not value:
        if re.search(r"country|land\b|where .*(based|live|located)", label, re.I):
            value = values.get("country", "")
        elif re.search(r"how did you (hear|find)|wie .*erfahren|source", label, re.I):
            value = values.get("how_did_you_hear", "")
    if not value:
        return ""
    if key == "gender":
        male = re.match(r"\s*(male|man|m)\b", value, re.I)
        want = r"^\s*(male|man|männlich|maennlich|mann|m)\b" if male else r"^\s*(female|woman|weiblich|frau|w|f)\b"
        return next((o for o in real if re.match(want, o, re.I)), "")
    yes_no = all(YES.match(o) or NO.match(o) for o in real)
    if yes_no and not (YES.match(value) or NO.match(value)) and key in AFFIRMATIVE:
        value = "Yes"                       # "Open to hybrid or on-site" answers a Yes/No question with Yes
    if YES.match(value) or NO.match(value):
        pattern = YES if YES.match(value) else NO
        return next((o for o in real if pattern.match(o)), "")
    low = value.lower()
    exact = next((o for o in real if o.strip().lower() == low), "")
    if exact:
        return exact
    contains = [o for o in real if o.strip().lower() in low or low in o.strip().lower()]
    if contains:
        return max(contains, key=len)
    words = set(re.findall(r"[a-zäöü]{4,}", low))
    scored = sorted(((len(words & set(re.findall(r"[a-zäöü]{4,}", o.lower()))), o) for o in real), reverse=True)
    if scored and scored[0][0] > 0:
        return scored[0][1]
    if key == "how_did_you_hear":
        return next((o for o in real if re.search(r"website|career|karriere|company|other|andere", o, re.I)), "")
    return ""


def claude_choose(question: str, options: list[str], job: dict, profile: dict) -> str:
    """Optional: let Claude pick an option for a question we have no saved answer for."""
    key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    real = [o for o in options if not PLACEHOLDER.match(o)]
    if not key or not real or SENSITIVE.search(question):
        return ""
    try:
        from .llm import make_client
        client = make_client(key)
        facts = {k: profile.get(k) for k in ("default_summary", "experience", "skills", "education",
                                             "languages", "relocation", "answers")}
        msg = client.messages.create(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
            max_tokens=1000,             # room for the model to think before the short answer
            system=("Pick the option that truthfully answers a job-application question for the candidate, "
                    "using ONLY the candidate facts. Reply with the exact option text, or NONE if the facts "
                    "do not clearly answer it."),
            messages=[{"role": "user", "content":
                       f"Question: {question}\nOptions:\n" + "\n".join(f"- {o}" for o in real) +
                       f"\n\nJob: {job.get('title')} at {job.get('company')}\n"
                       f"Candidate facts: {json.dumps(facts, ensure_ascii=False)[:6000]}"}],
        )
        answer = "".join(getattr(b, "text", "") for b in msg.content).strip().strip('"').lstrip("- ")
        return next((o for o in real if o.strip() == answer), "")
    except Exception as exc:
        log.warning("Claude choice failed: %s", exc)
        return ""


SUBMIT_TEXT = re.compile(r"submit|apply|send|bewerb|absenden|senden", re.I)


def value_map(profile: dict, letter_text: str = "") -> dict[str, str]:
    me = profile.get("personal", {})
    answers = profile.get("answers", {}) or {}
    exp0 = (profile.get("experience") or [{}])[0]
    values = {
        "first_name": me.get("first_name", ""),
        "last_name": me.get("last_name", ""),
        "full_name": f"{me.get('first_name', '')} {me.get('last_name', '')}".strip(),
        "email": me.get("email", ""),
        "phone": me.get("phone", ""),
        "linkedin": me.get("linkedin", ""),
        "github": me.get("github", ""),
        "city": me.get("city", ""),
        "location": ", ".join(x for x in (me.get("city", ""), me.get("country", "Germany")) if x),
        "current_company": exp0.get("company", ""),
        "current_title": exp0.get("title", ""),
        "cover_letter_text": letter_text,
        "country": me.get("country", "Germany"),
        "xing": me.get("xing", ""),
    }
    values.update({k: str(v) for k, v in answers.items() if v})
    return values


def first_person_summary(profile: dict) -> str:
    text = (profile.get("default_summary") or "").strip()
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    out = [f"I am {'an' if sentences[0][:1].lower() in 'aeiou' else 'a'} {sentences[0][:1].lower()}{sentences[0][1:]}"]
    for sentence in sentences[1:]:
        if re.match(r"(Strong|Experienced|Skilled|Focused|Completing|Seeking)\b", sentence):
            sentence = "I am " + sentence[:1].lower() + sentence[1:]
        out.append(sentence)
    return " ".join(out).replace(" and seeking ", " and I am looking for ")


def draft_answers(profile: dict, letter_paragraphs: list[str]) -> dict[str, str]:
    """Answers to common open questions, built from the tailored letter (facts from the profile only)."""
    paras = [p.strip() for p in letter_paragraphs if p.strip()]
    return {
        "why_us": paras[0] if paras else "",
        "why_you": paras[1] if len(paras) > 1 else "",
        "about_you": first_person_summary(profile),
    }


def match_question(label: str) -> str:
    for pattern, key in QUESTION_RULES:
        if pattern.search(label):
            return key
    return ""


def claude_answer(question: str, job: dict, profile: dict, letter_paragraphs: list[str]) -> str:
    """Optional: a fresh answer to the exact question, written by Claude from the same facts."""
    key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        return ""
    try:
        from .llm import make_client
        client = make_client(key)
        facts = {k: profile.get(k) for k in ("default_summary", "experience", "skills", "projects",
                                             "education", "languages", "relocation")}
        msg = client.messages.create(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
            max_tokens=1500,
            system=("Answer one job-application question for the candidate, in the first person, in English, "
                    "50-110 words, plain text. Use ONLY facts from the candidate profile and cover letter; "
                    "never invent experience, numbers or tools. Be specific to the company and role.\n\n"
                    + STYLE_RULES),
            messages=[{"role": "user", "content":
                       f"Question: {question}\n\nCompany: {job.get('company')}\nRole: {job.get('title')}\n"
                       f"Job ad (excerpt): {(job.get('description') or '')[:3000]}\n\n"
                       f"Cover letter: {' '.join(letter_paragraphs)}\n\n"
                       f"Candidate profile: {json.dumps(facts, ensure_ascii=False)[:8000]}"}],
        )
        return tidy("".join(getattr(b, "text", "") for b in msg.content).strip())
    except Exception as exc:
        log.warning("Claude answer failed (%s); using the cover-letter draft", exc)
        return ""


def match_field(label: str, values: dict[str, str]) -> tuple[str, str]:
    """Return (key, value) for a form label, or ('', '') if we should not touch it."""
    if YEARS_Q.search(label) and (EXPERIENCE_Q.search(label) or re.search(r"how many|wie viele", label, re.I)):
        low = label.lower()
        for tool in TOOL_YEARS:
            if re.search(rf"(?<![\w]){re.escape(tool)}", low):
                key = "years_" + tool.replace(" ", "_")
                return key, values.get(key, "")
        return "years_experience", values.get("years_experience", "")
    for pattern, key in FIELD_RULES:
        if pattern.search(label):
            return key, values.get(key, "")
    return "", ""


def name_part(hint: str, label: str) -> str:
    """first_name / last_name from a box's placeholder, name or autocomplete ("First", "family-name" ...)."""
    short_label = label if len(label) <= 25 else ""          # never a long question ("your first 90 days")
    text = f"{hint} {short_label}".lower()
    if re.search(r"\b(first|given[- ]?name|firstname|first_name|vorname|fname)\b", text):
        return "first_name"
    if re.search(r"\b(last|family[- ]?name|lastname|last_name|surname|nachname|lname)\b", text):
        return "last_name"
    return ""


def start_date_for(value: str, input_type: str, hint: str) -> str:
    """'Immediately' does not fit a date box: use two weeks from today in the box's own format."""
    from datetime import date, timedelta
    if re.search(r"\d", value or "") and not re.search(r"immediately|sofort", value or "", re.I):
        return value
    looks_like_date = input_type == "date" or re.search(r"dd|tt|mm|yyyy|jjjj|date|datum", hint, re.I)
    if not looks_like_date:
        return value or "Immediately"
    day = date.today() + timedelta(days=14)
    if input_type == "date" or re.search(r"yyyy-mm|jjjj-mm", hint, re.I):
        return day.isoformat()
    if re.search(r"mm/dd", hint, re.I):
        return day.strftime("%m/%d/%Y")
    return day.strftime("%d.%m.%Y")


def fit_to_input(value: str, input_type: str) -> str:
    """Adapt a saved answer to the input type: numbers for number fields, YYYY-MM-DD for date fields."""
    if input_type == "number":
        m = re.search(r"\d{1,3}(?:[.,]\d{3})+(?!\d)|\d+(?:[.,]\d+)?", value)
        if not m:
            return ""
        text = m.group(0)
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", text):   # 55,000 or 55.000 -> 55000
            text = re.sub(r"[.,]", "", text)
        number = float(text.replace(",", "."))
        return str(int(round(number))) if number >= 1 else "1"
    if input_type == "date":
        m = re.match(r"\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s*$", value)
        if m:
            return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
        return value if re.match(r"\d{4}-\d{2}-\d{2}$", value) else ""
    return value


def letter_plain_text(job: dict, profile: dict, paragraphs: list[str]) -> str:
    name = f"{profile['personal']['first_name']} {profile['personal']['last_name']}"
    company = job.get("company") or "Hiring Team"
    return f"Dear {company} Hiring Team,\n\n" + "\n\n".join(paragraphs) + f"\n\nKind regards,\n{name}"


@dataclass
class FillReport:
    filled: list[str] = field(default_factory=list)
    uploaded: list[str] = field(default_factory=list)
    drafted: list[str] = field(default_factory=list)
    needs_you: list[str] = field(default_factory=list)
    agent: list[str] = field(default_factory=list)          # what the application agent checked and fixed


LABEL_JS = """el => {
  const byFor = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
  const wrap = el.closest('label, .field, .application-question, fieldset, [class*="field" i], [class*="question" i]');
  const byIds = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean)
                .map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
  // Material UI and similar: the label is a sibling box in the same small container, not linked to the input
  let near = '';
  for (let a = el.parentElement, i = 0; a && i < 4 && !near; a = a.parentElement, i++) {
    const lab = a.querySelector('label, legend, [class*="label" i]');
    if (lab && lab !== el && (lab.innerText || '').trim()
        && a.querySelectorAll('input:not([type=hidden]), textarea:not([readonly]), select').length <= 1) near = lab.innerText;
  }
  const text = (byFor && byFor.innerText) || (el.labels && el.labels[0] && el.labels[0].innerText)
             || el.getAttribute('aria-label') || byIds || el.placeholder || near
             || (wrap && wrap.innerText.split('\\n')[0])
             || (el.name || el.id || '').replace(/[_\\-.]+/g, ' ').replace(/\\bquestion \\d+\\b/i, '') || '';
  const hint = [el.placeholder, el.name, el.id, el.getAttribute('autocomplete')].filter(Boolean).join(' ');
  return {label: text.trim().slice(0, 160), hint: hint.slice(0, 160), type: (el.type || el.tagName).toLowerCase(),
          required: el.required || el.getAttribute('aria-required') === 'true',
          value: el.value || '',
          // hidden twins (Material UI keeps a locked, invisible copy of every multi-line box) are not fields
          visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                   && getComputedStyle(el).visibility !== 'hidden' && el.getAttribute('aria-hidden') !== 'true'
                   && !(el.readOnly && el.tabIndex < 0)};
}"""

BANNER_JS = """() => {
  const b = document.createElement('div');
  b.textContent = 'Job Hunter filled this form. Review every field, fix anything wrong, then click Submit yourself.';
  b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#1f6feb;color:#fff;' +
                    'font:600 15px sans-serif;padding:10px 16px;text-align:center';
  document.body.appendChild(b);
}"""


def _pick_suggestion(page, el, value: str) -> None:
    """Typed into an autocomplete field: choose the first suggestion that matches."""
    try:
        page.wait_for_timeout(1200)
        first = value.split(",")[0].strip()
        option = page.get_by_role("option", name=re.compile(re.escape(first), re.I)).first
        if option.count():
            option.click()
        else:
            el.press("ArrowDown")
            el.press("Enter")
    except Exception:
        pass


def _choose_in_widget(page, el, label: str, values: dict) -> str:
    """Custom dropdowns (role=combobox, e.g. Ashby, Workable): open, read the options, click the right one."""
    try:
        el.click()
        page.wait_for_timeout(700)
        options = page.get_by_role("option")
        texts = [t.strip() for t in options.all_inner_texts()]
        choice = choose_option(label, texts, values) if texts else ""
        if not choice:
            page.keyboard.press("Escape")
            return ""
        options.nth(texts.index(choice)).click()
        return choice
    except Exception:
        return ""


MANUAL_ONLY = re.compile(r"smartrecruiters\.com/oneclick-ui|myworkdayjobs\.com|successfactors|recruitee\.com|"
                         r"jobs\.lever\.co|jobs\.ea\.com|ea\.avature\.net|"                 # human check fails when filled
                         r"/o/[^/]+/c/new|"
                         r"linkedin\.com|indeed\.|stepstone\.|xing\.com|arbeitnow\.|glassdoor\.", re.I)


def manual_only(url: str) -> bool:
    """Application sites that block automated browsers: these open in your normal browser instead.
    Includes Workday and SuccessFactors on a company's own web address (jobs.uniper.energy/job/.../1459721633/)."""
    from .collectors.ats import SUCCESSFACTORS_LINK, WORKDAY_LINK
    url = url or ""
    return bool(MANUAL_ONLY.search(url) or WORKDAY_LINK.search(url) or SUCCESSFACTORS_LINK.search(url)
                or "utm_source=J2WRSS" in url)


def normalize_url(url: str) -> str:
    """'www.firma.de/jobs' -> 'https://www.firma.de/jobs'; strips spaces and markdown-style brackets."""
    url = (url or "").strip().strip("<>[]()")
    if url and not re.match(r"^(https?|file)://", url, re.I):
        url = "https://" + url.lstrip("/")
    return url


# Path words of a company's general job pages (siemens.de/jobboerse, x.com/de/karriere/stellenangebote):
# such a link shows the whole job board, or an error, not this ad.
GENERIC_PAGES = {
    "jobboerse", "jobbörse", "jobs", "job", "karriere", "career", "careers", "karriereportal", "stellen",
    "stellenangebote", "stellenmarkt", "jobsuche", "jobportal", "offene-stellen", "vacancies", "openings",
    "join-us", "joinus", "work-with-us", "arbeiten-bei-uns", "bewerben", "jobangebote", "search", "suche",
    "index.html", "index.php", "home", "start", "de", "en", "de-de", "en-us", "en-gb", "global", "germany",
}


def is_homepage(url: str) -> bool:
    """True for links that only point at a company's front page or its general job board (no specific job)."""
    from urllib.parse import unquote, urlparse
    parts = urlparse(normalize_url(url))
    if not parts.netloc or parts.query:
        return False
    words = [w.lower() for w in unquote(parts.path).strip("/").split("/") if w]
    return all(w in GENERIC_PAGES for w in words)


def target_url(job: dict) -> str:
    """The page to open: the application link, unless it is just a homepage; then the job ad."""
    apply = normalize_url(job.get("apply_url") or "")
    ad = normalize_url(job.get("url") or "")
    if apply and not (is_homepage(apply) and ad):
        return apply
    return ad or apply


# Buttons and links that OPEN an application form (never the final send button: those say submit/absenden/senden).
OPEN_FORM = re.compile(r"^\s*(jetzt\s+|online\s+|direkt\s+|hier\s+)?(bewerben|apply)(\s+(now|online|for this (job|position|role)|here|"
                       r"jetzt|direkt|online|hier|über unser (karriere)?portal))?\s*[!»>→]*\s*$|"
                       r"^\s*(zur|zum)\s+(bewerbung|bewerbungsformular|online-?bewerbung)\s*[»>→]*\s*$|"
                       r"^\s*(to the )?application( form)?\s*[»>→]*\s*$|^\s*(start|begin) (application|applying)\s*$|"
                       r"^\s*bewerbung starten\s*$|^\s*i'?m interested\s*$|^\s*apply (with|via) (cv|resume|email)\s*$", re.I)
NOT_OPENER = re.compile(r"submit|absenden|senden|send\b|linkedin|indeed|xing|login|log in|anmelden|sign in|register", re.I)


def _has_form(page) -> bool:
    try:
        return page.locator("input[type=file], input[type=email], input[name*=mail i], "
                            "input[autocomplete=given-name]").count() > 0
    except Exception:
        return False


def open_application_form(page, report=None, clicks: int = 3):  # noqa: ARG001
    """From a job ad to its form: click "Apply" / "Jetzt bewerben" (up to `clicks` times), following a new tab
    if the form opens there. Returns the page that holds the form (or the last page reached)."""
    for _ in range(clicks):
        if _has_form(page):
            return page
        opener = None
        for role in ("button", "link"):
            found = page.get_by_role(role, name=OPEN_FORM)
            try:
                for i in range(min(found.count(), 6)):
                    el = found.nth(i)
                    name = (el.inner_text(timeout=1500) or el.get_attribute("aria-label") or "").strip()
                    if el.is_visible() and not NOT_OPENER.search(name):
                        opener = el
                        break
            except Exception:
                continue
            if opener is not None:
                break
        if opener is None:
            return page
        try:
            with page.context.expect_page(timeout=4000) as new_tab:
                opener.click()
            page = new_tab.value                       # the form opened in a new tab
            page.wait_for_load_state("domcontentloaded", timeout=30_000)
        except Exception:
            pass                                       # same tab (or nothing new): stay on this page
        page.wait_for_timeout(2500)
        if manual_only(page.url):                      # led to Workday / SuccessFactors / a job board
            return page
    return page


def _try(action) -> bool:
    """One field action; a field that will not take input (hidden, read-only, covered) is skipped, not fatal."""
    try:
        action()
        return True
    except Exception as exc:
        log.debug("Skipped a field: %s", str(exc).splitlines()[0][:120])
        return False


def _put(el, text: str) -> bool:
    """Type text into a box and check it stayed; some sites (React/Material UI) need real key presses."""
    if not _try(lambda: el.fill(text, timeout=5000)):
        return False
    try:
        if el.input_value(timeout=2000).strip() == text.strip():
            return True
        el.click(timeout=3000)
        el.press("Control+A")
        el.press_sequentially(text, delay=3, timeout=60_000)
        return el.input_value(timeout=2000).strip() == text.strip()
    except Exception as exc:
        log.debug("Could not type into a field: %s", str(exc).splitlines()[0][:120])
        return False


def _open_browser(pw, headless: bool, profile: str = "browser-profile"):
    """Tests: a throwaway headless Chromium. You: your installed Google Chrome with its own lasting
    profile (cookies and site sign-ins are kept), so "verify you are human" checks behave like in a
    normal browser. You solve such checks yourself; Job Hunter never touches them."""
    if headless:
        browser = pw.chromium.launch(headless=True)
        return browser, browser.new_page()
    from .config import DATA_DIR
    profile_dir = DATA_DIR / profile
    profile_dir.mkdir(parents=True, exist_ok=True)
    # a profile must always be opened by the SAME browser: cookies Edge saved cannot be read by Chrome
    try:
        used = (profile_dir / ".jobhunter-browser").read_text(encoding="utf-8").strip()
    except OSError:
        used = ""
    order = [c for c in (used or None, "chrome", "msedge", None) if c != "chromium"] if used else ["chrome", "msedge", None]
    for channel in dict.fromkeys(order):
        try:
            kwargs = {"channel": channel} if channel else {}
            context = pw.chromium.launch_persistent_context(str(profile_dir), headless=False, no_viewport=True,
                                                            ignore_default_args=["--disable-extensions"],  # your password manager
                                                            **kwargs)
            try:                                       # the sign-in window (social-setup) must use the same browser
                (profile_dir / ".jobhunter-browser").write_text(channel or "chromium", encoding="utf-8")
            except OSError:
                pass
            page = context.new_page()                  # a fresh tab; Chrome may close its own start tab
            for extra in context.pages:
                if extra is not page and extra.url in ("about:blank", "chrome://newtab/", ""):
                    try:
                        extra.close()
                    except Exception:
                        pass
            return context, page
        except Exception as exc:
            log.debug("Browser %s not available: %s", channel or "chromium", exc)
    browser = pw.chromium.launch(headless=False)
    return browser, browser.new_page()


ANSWER_SHEET_KEYS = ["first_name", "last_name", "email", "phone", "city", "street", "postal_code", "country",
                     "linkedin", "github", "salutation", "gender", "date_of_birth", "nationality",
                     "earliest_start_date", "salary_expectation", "work_authorization", "requires_sponsorship",
                     "residence_permit", "highest_degree", "university", "graduation_date", "german_level",
                     "english_level", "years_experience", "relocation_answer", "work_model", "how_did_you_hear"]


INDIA = re.compile(r"\bindia\b|bengaluru|bangalore|hyderabad|chennai|pune|mumbai|delhi|gurugram|gurgaon|noida|"
                   r"kolkata|ahmedabad|kochi|coimbatore|\bIN\b", re.I)


def local_answers(values: dict, job: dict, profile: dict) -> dict:
    """Answers that depend on the job's country. Jobs in India: salary in Indian terms (answers.salary_expectation_india,
    e.g. "16 - 20 LPA") and notice period / start date for India if given (answers.earliest_start_date_india)."""
    from .salary import salary_for
    answers = profile.get("answers") or {}
    pay = salary_for(job, profile)[0]                                        # 45k, or 55k where the job pays more
    if pay:
        values = {**values, "salary_expectation": pay}
    if INDIA.search(f"{job.get('location') or ''}"):
        india_phone = (profile.get("personal") or {}).get("phone_india") or answers.get("phone_india")
        if india_phone:
            values = {**values, "phone": str(india_phone)}
        for key in ("salary_expectation", "earliest_start_date", "relocation_answer"):
            if answers.get(f"{key}_india"):
                values = {**values, key: str(answers[f"{key}_india"])}
    return values


def answer_sheet(job: dict, profile: dict) -> str:
    """Plain list of your answers, to copy by hand when a form can't be filled automatically."""
    values = local_answers(value_map(profile), job, profile)
    lines = [f"Answers for {job.get('company')} - {job.get('title')}", "=" * 60]
    for key in ANSWER_SHEET_KEYS:
        if values.get(key):
            lines.append(f"{key.replace('_', ' ').capitalize():<24} {values[key]}")
    return "\n".join(lines) + "\n"


def fill_page(page, job: dict, profile: dict, docs: dict, letter_paragraphs: list[str], report: "FillReport",
              ask=None):
    """Fill the application form already open in `page`: uploads, text fields, dropdowns, radio questions, the AI
    pass for what is left, and the application agent (fixes errors, walks "Next" steps). Never submits.
    Used by the laptop window below and by the server's apply runner (Jako)."""
    from .salary import for_job
    profile = for_job(profile, job)                     # this job's salary answer everywhere below (AI pass, agent)
    values = local_answers(value_map(profile, letter_plain_text(job, profile, letter_paragraphs)), job, profile)
    drafts = draft_answers(profile, letter_paragraphs)
    cv_file = docs.get("cv_pdf") or docs.get("cv_docx")
    letter_file = docs.get("letter_pdf") or docs.get("letter_docx")
    # File uploads
    file_inputs = page.locator("input[type=file]")
    for i in range(file_inputs.count()):
        el = file_inputs.nth(i)
        info = _safe_info(el)
        if info is None:          # field vanished or changed while the page loaded
            continue
        label = info["label"].lower()
        target = letter_file if re.search(r"cover|anschreiben|motivation", label) else cv_file
        if re.search(r"cover|anschreiben|motivation", label) or i == 0 or re.search(r"resume|cv|lebenslauf", label):
            if target and Path(target).exists():
                if not _try(lambda: el.set_input_files(target, timeout=10_000)):
                    report.needs_you.append(f"{info['label'] or 'file upload'} (upload yourself from _UPLOAD)")
                    continue
                report.uploaded.append(f"{info['label'] or 'file'} ← {Path(target).name}")

    # Text fields
    fields = page.locator("input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio]):"
                          "not([type=submit]):not([type=button]), textarea")
    for i in range(fields.count()):
        el = fields.nth(i)
        info = _safe_info(el)
        if info is None:          # field vanished or changed while the page loaded
            continue
        if not info["visible"] or info["value"]:
            continue
        key, value = match_field(info["label"], values)
        part = name_part(info.get("hint", ""), info["label"])
        if part and key in ("", "full_name", "first_name", "last_name"):
            key, value = part, values.get(part, "")      # "Name*" with separate First / Last boxes
        if key == "earliest_start_date":
            value = start_date_for(value, info["type"], info.get("hint", ""))
        value = fit_to_input(value, info["type"]) if value else value
        question = "" if key else match_question(info["label"])
        if value:
            if not _put(el, value):
                report.needs_you.append(f"{info['label'] or 'a field'} (type yourself)")
                continue
            try:
                combo = el.evaluate("e => e.getAttribute('role') === 'combobox' || !!e.getAttribute('aria-autocomplete')")
            except Exception:
                combo = False
            if combo:
                _try(lambda: _pick_suggestion(page, el, value))        # e.g. location fields that need a list choice
            report.filled.append(f"{info['label']} = {value[:60]}{'…' if len(value) > 60 else ''}")
        elif not key and not question and info["label"] and os.environ.get("ANTHROPIC_API_KEY") and \
                (info["type"] == "textarea" or info["label"].rstrip(" *").endswith("?")):
            # An open question we have no saved answer for: let Claude write one from your facts.
            answer = claude_answer(info["label"], job, profile, letter_paragraphs)
            if answer and _put(el, answer if info["type"] == "textarea" else answer[:250]):
                report.drafted.append(f"{info['label']} = {answer[:70]}…")
            elif info["required"] or answer:
                report.needs_you.append(info["label"] + (" (answer ready in form_answers.txt)" if answer else ""))
        elif question and (drafts.get(question) or os.environ.get("ANTHROPIC_API_KEY")):
            answer = claude_answer(info["label"], job, profile, letter_paragraphs) or drafts.get(question, "")
            if answer and _put(el, answer):
                report.drafted.append(f"{info['label']} = {answer[:70]}…")
        elif info["required"]:
            report.needs_you.append(info["label"] or "(unlabelled required field)")

    # Dropdowns: saved answers first, then Claude (if a key is set); sensitive ones -> "prefer not to say".
    selects = page.locator("select")
    for i in range(selects.count()):
        el = selects.nth(i)
        info = _safe_info(el)
        if info is None:          # field vanished or changed while the page loaded
            continue
        if not info["visible"]:
            continue
        options = el.evaluate("e => [...e.options].map(o => o.text.trim())")
        current = el.evaluate("e => e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : ''")
        if current and not PLACEHOLDER.match(current):
            continue
        choice = choose_option(info["label"], options, values) or claude_choose(info["label"], options, job, profile)
        if choice and _try(lambda: el.select_option(label=choice, timeout=5000)):
            report.filled.append(f"{info['label']} = {choice}")
        elif info["required"]:
            report.needs_you.append(f"{info['label']} (choose yourself)")

    # Radio-button questions (Yes/No etc.), grouped by name.
    groups = page.evaluate("""() => {
      const out = {};
      for (const r of document.querySelectorAll('input[type=radio]')) {
        if (!r.name || !(r.offsetWidth || r.offsetHeight || r.getClientRects().length)) continue;
        const g = out[r.name] || (out[r.name] = {question: '', options: [], ids: [], checked: false, required: false});
        const lab = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
        g.options.push(((lab && lab.innerText) || r.value || '').trim());
        g.ids.push(r.id || '');
        g.checked = g.checked || r.checked;
        g.required = g.required || r.required;
        if (!g.question) {
          const box = r.closest('fieldset, [role=radiogroup], .application-question, [class*=question], [class*=field]');
          const legend = box && box.querySelector('legend, label:not(:has(input)), [class*=label], h3, h4, p');
          g.question = ((legend && legend.innerText) || (box && box.innerText.split('\\n')[0]) || r.name).trim();
        }
      }
      return out;
    }""")
    for name, g in groups.items():
        if g["checked"]:
            continue
        choice = choose_option(g["question"], g["options"], values) or \
            claude_choose(g["question"], g["options"], job, profile)
        if choice:
            idx = g["options"].index(choice)
            radio = page.locator(f'input[type=radio][name="{name}"]').nth(idx)
            if not _try(lambda: radio.check(timeout=5000)):
                report.needs_you.append(f"{g['question'][:60]} (choose yourself)")
                continue
            report.filled.append(f"{g['question'][:60]} = {choice}")
        else:
            report.needs_you.append(f"{g['question'][:60]} (choose yourself)")

    # Required checkboxes are usually privacy / terms consent: that is your decision, so they stay for you.
    boxes = page.locator("input[type=checkbox][required]")
    for i in range(boxes.count()):
        info = _safe_info(boxes.nth(i))
        if info is None:          # field vanished or changed while the page loaded
            continue
        if info["visible"]:
            report.needs_you.append(f"{info['label'][:60]} (tick yourself)")
    combos = page.locator("[role=combobox]:not(input)")
    for i in range(combos.count()):
        el = combos.nth(i)
        info = _safe_info(el)
        if info is None:          # field vanished or changed while the page loaded
            continue
        if not info["visible"] or info["value"]:
            continue
        choice = _choose_in_widget(page, el, info["label"], values) if info["label"] else ""
        if choice:
            report.filled.append(f"{info['label'][:60]} = {choice[:40]}")
        elif info["required"]:
            report.needs_you.append(f"{info['label'][:60]} (choose yourself)")

    # Everything still empty: your earlier answers, then the AI (only your facts), then you (asked once).
    try:
        from .formfill_ai import complete_form
        complete_form(page, job, profile, report, ask=ask)
    except Exception as exc:
        log.warning("AI filling pass stopped: %s", str(exc).splitlines()[0][:160])

    # The application agent: checks the whole form against your facts, fixes mistakes and site errors,
    # walks through "Next" steps, and stops before the final Submit.
    try:
        from .apply_agent import run as agent_run
        for line in agent_run(page, job, profile, {"cv": cv_file, "letter": letter_file}, report, ask=ask):
            log.info("  Agent: %s", line[:140])
    except Exception as exc:
        log.warning("Application agent stopped: %s", str(exc).splitlines()[0][:160])
    return page


def fill(job: dict, profile: dict, docs: dict, letter_paragraphs: list[str], headless: bool = False,
         inspect=None, ask=None) -> FillReport:
    from playwright.sync_api import sync_playwright

    url = target_url(job)
    report = FillReport()

    with sync_playwright() as pw:
        browser, page = _open_browser(pw, headless)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            browser.close()
            raise RuntimeError(f"Could not open {url} ({str(exc).splitlines()[0]})") from None
        page.wait_for_timeout(2500)

        # Most ads show the form only after clicking "Apply" / "Jetzt bewerben" (this opens the form, it never
        # submits). Up to 3 clicks, following a new tab when the form opens there.
        page = open_application_form(page, report)

        fill_page(page, job, profile, docs, letter_paragraphs, report, ask=ask)

        # Mark the submit button, never click it.
        page.evaluate(BANNER_JS)
        buttons = page.locator("button, input[type=submit]")
        for i in range(buttons.count()):
            btn = buttons.nth(i)
            text = (btn.inner_text() if btn.evaluate("e => e.tagName") == "BUTTON" else btn.get_attribute("value")) or ""
            if SUBMIT_TEXT.search(text):
                btn.evaluate("e => { e.style.outline = '4px solid #d1242f'; e.scrollIntoView({block:'center'}); }")

        if inspect:  # test hook: look at the page before it closes
            inspect(page)
        log.info("Form: %d filled, %d uploaded, %d answers drafted, %d left for you",
                 len(report.filled), len(report.uploaded), len(report.drafted), len(report.needs_you))
        for item in report.needs_you:
            log.info("  Left for you: %s", item[:110])
        if not headless:
            print("\nThe form is open in the browser. Review it, submit it yourself, then close the window.")
            page.wait_for_event("close", timeout=0)
        browser.close()
    return report
