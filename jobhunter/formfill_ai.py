"""Second pass of the form filler: every field still empty after the normal matching.

1. Answers you gave before (data/form-answers.json) are used first.
2. One AI request gets all remaining fields with your profile and must answer ONLY from your facts:
   an exact value, the exact option for dropdowns / yes-no buttons ("Other" when your college or
   country is not in the list), or null when it does not know.
3. What nobody knows is asked in the black window (if one is open) and remembered for every later form;
   unanswered questions wait on the dashboard's Questions page.
Sensitive questions (gender, ethnicity, disability ...) are never answered by the AI, consent boxes are never
ticked, and the form is never submitted.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re

log = logging.getLogger("jobhunter")

OTHER = re.compile(r"^\s*(other|others|sonstig\w*|andere\w*|anderes|weitere|not listed|nicht aufgeführt|none of the above)\b", re.I)
SPECIFY = re.compile(r"specify|please state|if other|falls (andere|sonstig)|bitte angeben|other\b.*\?|sonstig", re.I)
PLACEHOLDER = re.compile(r"^\s*$|^\s*(select|choose|please select|bitte (wählen|auswählen)|--|—|auswählen|wählen)", re.I)
SKIP_LABEL = re.compile(r"password|passwort|captcha|i agree|ich stimme|consent|einwillig|datenschutz|privacy|terms|"
                        r"newsletter|marketing", re.I)


# ----------------------------------------------------------------------------------------- remembered answers
def _file():
    from . import config
    return config.DATA_DIR / "form-answers.json"


def norm(question: str) -> str:
    q = re.sub(r"\(optional\)|\*|[^\w\s]", " ", (question or "").lower())
    return re.sub(r"\s+", " ", q).strip()[:200]


def load() -> dict:
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    try:
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log.warning("Could not save your form answers: %s", exc)


def remembered(question: str) -> str:
    """Your saved answer: same wording first, else (RAG) a saved question that clearly means the same."""
    from .salary import SALARY_Q
    if SALARY_Q.search(question or ""):
        return ""                                   # salary is decided per job (salary.py), never a saved answer
    entry = load().get(norm(question))
    if (entry or {}).get("answer"):
        return entry["answer"]
    try:
        from .rag import similar_answer
        answer, source, score = similar_answer(question)
    except Exception:
        return ""
    if answer:
        log.info("Form: '%s' answered like your saved answer to '%s' (similarity %.2f)", question[:60], source[:60], score)
    return answer


def ask_later(question: str, options: list[str], job: dict) -> None:
    """Keep an unknown question for the Questions page (once per question)."""
    data = load()
    key = norm(question)
    if not key:
        return
    entry = data.setdefault(key, {"question": question.strip(" *"), "answer": "", "options": [],
                                  "asked": dt.date.today().isoformat(), "jobs": []})
    entry["options"] = entry.get("options") or [o for o in options if not PLACEHOLDER.match(o)][:40]
    where = f"{job.get('company', '')} - {job.get('title', '')}".strip(" -")
    if where and where not in entry["jobs"]:
        entry["jobs"] = (entry["jobs"] + [where])[-5:]
    _save(data)


def save_answer(question: str, answer: str) -> None:
    data = load()
    key = norm(question)
    if not key:
        return
    entry = data.setdefault(key, {"question": question.strip(" *"), "options": [], "jobs": [],
                                  "asked": dt.date.today().isoformat()})
    entry["answer"] = (answer or "").strip()
    entry["answered"] = dt.date.today().isoformat()
    _save(data)


def pending() -> list[dict]:
    return [dict(v, key=k) for k, v in load().items() if not v.get("answer")]


# ----------------------------------------------------------------------------------------- the page
COLLECT_JS = r"""(labelOf) => {
  const label = new Function('return ' + labelOf)();
  const shown = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
      && getComputedStyle(e).visibility !== 'hidden' && e.getAttribute('aria-hidden') !== 'true';
  for (const old of document.querySelectorAll('[data-jh]')) old.removeAttribute('data-jh');   // earlier rounds
  const out = []; let n = 0;
  const mark = e => { const id = 'jh' + (n++); e.setAttribute('data-jh', id); return id; };
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const t = (e.type || '').toLowerCase();
    if (!shown(e) || e.disabled || e.readOnly) continue;
    if (['hidden','file','checkbox','radio','submit','button','image','reset','password','search'].includes(t)) continue;
    if (e.tagName === 'SELECT') {
      const cur = e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : '';
      out.push({id: mark(e), kind: 'select', label: label(e).label, required: e.required, current: cur,
                options: [...e.options].map(o => o.text.trim())});
    } else if (!e.value) {
      out.push({id: mark(e), kind: e.tagName === 'TEXTAREA' ? 'textarea' : 'text', type: t, label: label(e).label,
                required: e.required || e.getAttribute('aria-required') === 'true', options: []});
    }
  }
  const groups = {};
  for (const r of document.querySelectorAll('input[type=radio]')) {
    if (!r.name || !(r.offsetWidth || r.offsetHeight || r.getClientRects().length)) continue;
    const g = groups[r.name] || (groups[r.name] = {radios: [], checked: false});
    g.radios.push(r); g.checked = g.checked || r.checked;
  }
  for (const [name, g] of Object.entries(groups)) {
    if (g.checked) continue;
    const opts = g.radios.map(r => {
      const lab = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
      return ((lab && lab.innerText) || r.value || '').trim();
    });
    const box = g.radios[0].closest('fieldset, [role=radiogroup], [class*=question i], [class*=field i]');
    const legend = box && box.querySelector('legend, label:not(:has(input)), [class*=label i], h3, h4, p');
    const q = ((legend && legend.innerText) || (box && box.innerText.split('\n')[0]) || name).trim();
    g.radios.forEach((r, i) => r.setAttribute('data-jh-opt', String(i)));
    out.push({id: mark(g.radios[0]), kind: 'radio', name, label: q, options: opts,
              required: g.radios.some(r => r.required)});
  }
  for (const c of document.querySelectorAll('[role=combobox]:not(input), [aria-haspopup=listbox]:not(input)')) {
    if (!shown(c)) continue;
    const text = (c.innerText || '').trim();
    if (text && !/^(select|choose|please|bitte|auswählen|wählen|—|-)/i.test(text) && text.length > 1) continue;
    out.push({id: mark(c), kind: 'combo', label: label(c).label, required: c.getAttribute('aria-required') === 'true',
              options: []});
  }
  return out;
}"""


def collect(page) -> list[dict]:
    from .autofill import LABEL_JS
    try:
        fields = page.evaluate(COLLECT_JS, LABEL_JS)
    except Exception as exc:
        log.debug("Could not read the form fields: %s", exc)
        return []
    out = []
    for f in fields:
        f["label"] = (f.get("label") or "").strip()
        if f["kind"] == "select" and f.get("current") and not PLACEHOLDER.match(f["current"]):
            continue                                   # already chosen
        if not f["label"] or SKIP_LABEL.search(f["label"]):
            continue
        out.append(f)
    return out


def _combo_options(page, el) -> list[str]:
    try:
        el.click(timeout=3000)
        page.wait_for_timeout(600)
        texts = [t.strip() for t in page.get_by_role("option").all_inner_texts()]
        page.keyboard.press("Escape")
        return [t for t in texts if t]
    except Exception:
        return []


def pick(options: list[str], value: str) -> str:
    """The option that matches a value; 'Other' when the value is not in the list."""
    real = [o for o in options if not PLACEHOLDER.match(o)]
    if not real or not value:
        return ""
    low = value.strip().lower()
    for test in (lambda o: o.strip().lower() == low,
                 lambda o: low in o.strip().lower() or o.strip().lower() in low):
        hit = [o for o in real if test(o)]
        if hit:
            return min(hit, key=lambda o: abs(len(o) - len(value)))
    return next((o for o in real if OTHER.match(o)), "")


def put(page, f: dict, value: str) -> str:
    """Enter a value into one field. Returns what was entered ('' if nothing)."""
    from .autofill import _put, _try
    el = page.locator(f'[data-jh="{f["id"]}"]').first
    kind = f["kind"]
    if kind in ("text", "textarea"):
        if f.get("type") == "number":
            value = re.sub(r"[^\d.,]", "", value)
        return value if value and _put(el, value) else ""
    if kind == "select":
        choice = pick(f["options"], value)
        return choice if choice and _try(lambda: el.select_option(label=choice, timeout=5000)) else ""
    if kind == "radio":
        choice = pick(f["options"], value)
        if not choice:
            return ""
        idx = f["options"].index(choice)
        radio = page.locator(f'input[type=radio][name="{f["name"]}"][data-jh-opt="{idx}"]').first
        return choice if _try(lambda: radio.check(timeout=5000)) else ""
    if kind == "combo":
        options = f.get("options") or _combo_options(page, el)
        choice = pick(options, value)
        if not choice:
            return ""
        try:
            el.click(timeout=3000)
            page.wait_for_timeout(500)
            page.get_by_role("option", name=choice, exact=True).first.click(timeout=3000)
            return choice
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return ""
    return ""


# ----------------------------------------------------------------------------------------- the AI
SYSTEM = (
    "You fill in a job application form for the candidate. You get the form fields (id, kind, label, options) and "
    "the candidate's facts. For every field return the value to enter, using ONLY the candidate's facts and their "
    "earlier answers - never invent anything (no made-up schools, grades, dates, numbers, people or links). "
    "Rules: for 'select', 'radio' and 'combo' fields return EXACTLY one of the given options; if the right answer "
    "(e.g. their university, country or degree) is not among the options, return the option that means Other. "
    "For a 'please specify' / 'if other' text field, return the real value. Dates as the label asks, otherwise "
    "DD.MM.YYYY. Free-text questions: 40-110 words, first person, plain English, specific to the job. "
    "Never answer questions about gender, ethnicity, race, disability, religion, sexual orientation or "
    "health - return null for those. If the facts do not contain the answer, return null. "
    'Reply with JSON only: {"<id>": "<value>" or null, ...}'
)


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    return {str(k): (str(v).strip() if v not in (None, "", "null", "NONE") else None) for k, v in data.items()}


def ai_values(fields: list[dict], job: dict, profile: dict, extra: dict | None = None) -> dict:
    key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if not key or not fields:
        return {}
    from .autofill import SENSITIVE
    asked = [{k: f[k] for k in ("id", "kind", "label", "options") if f.get(k)} for f in fields
             if not SENSITIVE.search(f["label"])]
    if not asked:
        return {}
    facts = {k: profile.get(k) for k in ("personal", "default_summary", "experience", "education", "skills",
                                         "languages", "certifications", "projects", "relocation", "answers")}
    from .salary import SALARY_Q
    earlier = {v["question"]: v["answer"] for v in load().values() if v.get("answer") and not SALARY_Q.search(v["question"])}
    try:
        from .llm import make_client
        msg = make_client(key).messages.create(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), max_tokens=4000, system=SYSTEM,
            messages=[{"role": "user", "content":
                       f"Job: {job.get('title')} at {job.get('company')}\n"
                       f"Job ad (excerpt): {(job.get('description') or '')[:2500]}\n\n"
                       f"Candidate facts: {json.dumps(facts, ensure_ascii=False, default=str)[:9000]}\n\n"
                       f"Candidate's earlier answers: {json.dumps(earlier, ensure_ascii=False)[:3000]}\n"
                       f"{('Already entered on this form: ' + json.dumps(extra, ensure_ascii=False)) if extra else ''}\n\n"
                       f"Fields: {json.dumps(asked, ensure_ascii=False)}"}])
        return _parse("".join(getattr(b, "text", "") for b in msg.content))
    except Exception as exc:
        log.warning("AI form filling failed: %s", exc)
        return {}


# ----------------------------------------------------------------------------------------- the pass
def complete_form(page, job: dict, profile: dict, report, ask=None, rounds: int = 2) -> None:
    """Fill every field still empty: remembered answers, then the AI, then your answer (asked once, remembered)."""
    entered: dict[str, str] = {}
    unknown: dict[str, dict] = {}
    for _ in range(rounds):                          # a second round catches "please specify" boxes that appear
        fields = [f for f in collect(page) if f["label"] not in entered]
        if not fields:
            break
        for f in fields:                             # combos: read their options once, so the AI can choose
            if f["kind"] == "combo" and not f["options"]:
                f["options"] = _combo_options(page, page.locator(f'[data-jh="{f["id"]}"]').first)
        todo = []
        for f in fields:
            known = remembered(f["label"])
            if known and put(page, f, known):
                entered[f["label"]] = known
                report.filled.append(f"{f['label'][:60]} = {known[:50]} (your earlier answer)")
            else:
                todo.append(f)
        values = ai_values(todo, job, profile, entered)
        for f in todo:
            value = values.get(f["id"])
            done = put(page, f, value) if value else ""
            if done:
                entered[f["label"]] = done
                (report.drafted if f["kind"] == "textarea" else report.filled).append(
                    f"{f['label'][:60]} = {done[:60]}{'…' if len(done) > 60 else ''}")
            else:
                unknown[f["label"]] = f
    for label in entered:                             # no longer "left for you"
        report.needs_you[:] = [n for n in report.needs_you if not n.startswith(label[:40])]

    still = {label: f for label, f in unknown.items() if label not in entered}
    for label, f in still.items():
        answer = ""
        if ask:
            try:
                answer = (ask(label, [o for o in f.get("options", []) if not PLACEHOLDER.match(o)]) or "").strip()
            except (EOFError, KeyboardInterrupt):
                ask = None
        if answer:
            save_answer(label, answer)
            done = put(page, f, answer)
            if done:
                report.filled.append(f"{label[:60]} = {done[:50]} (your answer)")
                report.needs_you[:] = [n for n in report.needs_you if not n.startswith(label[:40])]
                continue
        ask_later(label, f.get("options", []), job)
        if f.get("required") and not any(n.startswith(label[:40]) for n in report.needs_you):
            report.needs_you.append(f"{label[:60]} (on your Questions page)")


def console_ask(question: str, options: list[str]) -> str:
    """Ask in the black window; Enter skips (the question then waits on the Questions page)."""
    print(f"\nJob Hunter needs your answer:\n  {question}")
    if options:
        print("  Options: " + " | ".join(options[:15]))
    return input("  Your answer (Enter = skip): ")
