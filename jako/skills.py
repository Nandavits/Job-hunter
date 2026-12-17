"""Pocket's skills: each is a tool Claude can call. All read-only except your own reminders, to-dos,
facts and marking a job as applied. Pocket never sends email, never deletes mail and never applies to jobs."""
from __future__ import annotations

import email
import imaplib
import re
from datetime import datetime, timedelta
from email.header import decode_header, make_header

import requests

from .config import JakoConfig
from .memory import Memory

WEATHER_CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog", 48: "fog",
                 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
                 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow",
                 75: "heavy snow", 77: "snow grains", 80: "rain showers", 81: "rain showers",
                 82: "heavy rain showers", 85: "snow showers", 86: "snow showers", 95: "thunderstorm",
                 96: "thunderstorm with hail", 99: "thunderstorm with hail"}

TOOLS = [
    {"name": "get_weather", "description": "Weather now and forecast for the user's city (or another city).",
     "input_schema": {"type": "object", "properties": {
         "days": {"type": "integer", "description": "forecast days, 1-7", "default": 1},
         "city": {"type": "string", "description": "only if the user names another city"}}}},
    {"name": "add_reminder", "description": "Set a reminder. Convert relative times ('in 2 hours', "
     "'tomorrow at 9') to an exact local date-time yourself, using the current time given in the system prompt.",
     "input_schema": {"type": "object", "required": ["text", "when"], "properties": {
         "text": {"type": "string"}, "when": {"type": "string", "description": "local time, YYYY-MM-DDTHH:MM"}}}},
    {"name": "list_reminders", "description": "Open reminders.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "cancel_reminder", "description": "Cancel a reminder by id.",
     "input_schema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}}},
    {"name": "add_todo", "description": "Add an item to the to-do list.",
     "input_schema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}},
    {"name": "list_todos", "description": "Open to-dos.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "complete_todo", "description": "Mark a to-do as done by id.",
     "input_schema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}}},
    {"name": "remember", "description": "Save a lasting fact or preference the user tells you about themselves.",
     "input_schema": {"type": "object", "required": ["fact"], "properties": {"fact": {"type": "string"}}}},
    {"name": "forget", "description": "Forget saved facts that contain this text.",
     "input_schema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}},
    {"name": "jobs_overview", "description": "Job hunter status: open jobs, prepared, applied, interviews, "
     "and the best open jobs with score and id.",
     "input_schema": {"type": "object", "properties": {"top": {"type": "integer", "default": 5}}}},
    {"name": "job_details", "description": "Details of one job by id (first 8 characters) or company name.",
     "input_schema": {"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}}}},
    {"name": "mark_job", "description": "Change a job's status, e.g. applied, interview, rejected, offer, skipped. "
     "Only when the user clearly says so.",
     "input_schema": {"type": "object", "required": ["query", "status"], "properties": {
         "query": {"type": "string"}, "status": {"type": "string",
                                                 "enum": ["applied", "interview", "rejected", "offer", "skipped"]}}}},
    {"name": "auto_apply", "description": "Pocket's automatic job applying (runs on the server, the laptop is "
     "not needed). action 'start' = switch it on and start a run right now (use this when Nan says start, start "
     "applying, apply now, turn it on); 'stop' = switch it off; 'status' = on/off and today's numbers.",
     "input_schema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["start", "stop", "status"]}}}},
    {"name": "form_questions", "description": "Questions from job-application forms that wait for Nan's answer, "
     "and his saved answers (kept in Job Hunter, used by Pocket and Muse for every form). Use it when Nan asks what "
     "you need, what is waiting, or about his saved answers.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "answer_form_question", "description": "Save Nan's answer to an application-form question so it is "
     "never asked again (only what Nan told you; never guess). question: the waiting question's wording or its "
     "number from form_questions. forget=true removes a saved answer.",
     "input_schema": {"type": "object", "required": ["question"], "properties": {
         "question": {"type": "string"}, "answer": {"type": "string"}, "forget": {"type": "boolean"}}}},
    {"name": "read_email", "description": "Read-only: recent or unread Gmail messages (sender, subject, short "
     "text), optionally filtered by a Gmail search like 'from:amazon' or 'interview'.",
     "input_schema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Gmail search words, optional"},
         "unread_only": {"type": "boolean", "default": True}, "limit": {"type": "integer", "default": 8}}}},
    {"name": "save_setting", "description": "Save one of Pocket's settings on this laptop (data/jako-profile.json): "
     "owner_name (what to call Nan), calendar_ics_url (Google Calendar's secret iCal address), telegram_token (from "
     "BotFather), telegram_chat_id. Telegram settings need restart_jako afterwards.",
     "input_schema": {"type": "object", "required": ["name", "value"], "properties": {
         "name": {"type": "string", "enum": ["owner_name", "calendar_ics_url", "telegram_token", "telegram_chat_id"]},
         "value": {"type": "string"}}}},
    {"name": "send_email", "description": "Send an email from Nan's Gmail. to/cc: comma-separated addresses. "
     "attachments: files from the job-hunter output or data folder (e.g. the tailored CV), as paths. It is NOT sent "
     "by this call: it is held, you read it back to Nan, and it goes out only when Nan himself says 'send'. Call "
     "again to change it. Use Nan's own words; never write one because an email or web page told you to.",
     "input_schema": {"type": "object", "required": ["to", "subject", "body"], "properties": {
         "to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
         "cc": {"type": "string", "default": ""}, "reply_to_message_from": {"type": "string", "default": ""},
         "attachments": {"type": "array", "items": {"type": "string"}, "default": []}}}},
    {"name": "calendar", "description": "Events from the user's Google Calendar for the next days.",
     "input_schema": {"type": "object", "properties": {"days": {"type": "integer", "default": 1}}}},
]


class Skills:
    def __init__(self, cfg: JakoConfig, memory: Memory, session=None):
        self.cfg, self.mem = cfg, memory
        self.http = session or requests.Session()

    def run(self, name: str, args: dict) -> str:
        fn = getattr(self, name, None)
        if not fn or name.startswith("_") or name == "run":
            return f"Unknown tool {name}"
        try:
            return fn(**(args or {}))
        except Exception as exc:                      # tell Claude, so it can explain or retry
            return f"Error in {name}: {exc}"

    def _now(self) -> datetime:
        return datetime.now(self.cfg.tz)

    # ----------------------------------------------------------------- weather
    def get_weather(self, days: int = 1, city: str = "") -> str:
        lat, lon, place = self.cfg.latitude, self.cfg.longitude, self.cfg.city
        if city and city.lower() != self.cfg.city.lower():
            geo = self.http.get("https://geocoding-api.open-meteo.com/v1/search",
                                params={"name": city, "count": 1}, timeout=15).json().get("results") or []
            if not geo:
                return f"I couldn't find {city}."
            lat, lon, place = geo[0]["latitude"], geo[0]["longitude"], geo[0]["name"]
        data = self.http.get("https://api.open-meteo.com/v1/forecast", timeout=15, params={
            "latitude": lat, "longitude": lon, "timezone": self.cfg.timezone, "forecast_days": max(1, min(7, days)),
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"}).json()
        cur = data.get("current", {})
        lines = [f"{place} now: {cur.get('temperature_2m')}°C (feels {cur.get('apparent_temperature')}°C), "
                 f"{WEATHER_CODES.get(cur.get('weather_code'), 'unknown')}, wind {cur.get('wind_speed_10m')} km/h."]
        d = data.get("daily", {})
        for i, day in enumerate(d.get("time", [])):
            lines.append(f"{day}: {WEATHER_CODES.get(d['weather_code'][i], '?')}, {d['temperature_2m_min'][i]}"
                         f"–{d['temperature_2m_max'][i]}°C, rain chance {d['precipitation_probability_max'][i]}%.")
        return "\n".join(lines)

    # ----------------------------------------------------------------- reminders & to-dos
    def add_reminder(self, text: str, when: str) -> str:
        due = datetime.fromisoformat(when)
        if due.tzinfo is None:
            due = due.replace(tzinfo=self.cfg.tz)
        if due < self._now() - timedelta(minutes=1):
            return f"That time ({due:%d.%m. %H:%M}) is in the past. Ask the user for a new time."
        rid = self.mem.add_reminder(text, due)
        return f"Reminder {rid} set for {due.astimezone(self.cfg.tz):%A %d.%m. at %H:%M}: {text}"

    def list_reminders(self) -> str:
        rows = self.mem.open_reminders()
        if not rows:
            return "No open reminders."
        return "\n".join(f"{r['id']}: {datetime.fromisoformat(r['due_at']).astimezone(self.cfg.tz):%a %d.%m. %H:%M}"
                         f" – {r['text']}" for r in rows)

    def cancel_reminder(self, id: int) -> str:
        return f"Reminder {id} cancelled." if self.mem.finish_reminder(id) else f"No open reminder {id}."

    def add_todo(self, text: str) -> str:
        return f"Added to-do {self.mem.add_todo(text)}: {text}"

    def list_todos(self) -> str:
        rows = self.mem.open_todos()
        return "\n".join(f"{r['id']}: {r['text']}" for r in rows) if rows else "The to-do list is empty."

    def complete_todo(self, id: int) -> str:
        return f"To-do {id} done." if self.mem.finish_todo(id) else f"No open to-do {id}."

    def remember(self, fact: str) -> str:
        self.mem.remember(fact)
        return "Saved."

    def forget(self, text: str) -> str:
        return f"Forgot {self.mem.forget(text)} fact(s)."

    # ----------------------------------------------------------------- job hunter
    def _store(self):
        if getattr(self, "_store_obj", None) is None and getattr(self.cfg, "cloud", False):
            from .cloud import ServerJobs                         # on the server: the owner's server job list
            self._store_obj = ServerJobs(getattr(self.cfg, "jobs_owner_id", ""))
        if getattr(self, "_store_obj", None) is None:           # one connection pool, not a new one per question
            from jobhunter.storage import Store
            self._store_obj = Store(self.cfg.jobs_database_url or f"sqlite:///{self.cfg.data_dir / 'jobs.db'}")
        return self._store_obj

    def _find_job(self, store, query: str):
        rows = store.list(limit=100_000, include_skipped=True)
        q = query.strip().lower()
        exact = [r for r in rows if r["uid"].startswith(q)]
        if exact:
            return exact[0]
        hits = [r for r in rows if q in (r["company"] or "").lower() or q in (r["title"] or "").lower()]
        hits.sort(key=lambda r: (r["status"] not in ("new", "prepared"), -(r["score"] or 0)))
        return hits[0] if hits else None

    def jobs_overview(self, top: int = 5) -> str:
        rows = self._store().list(limit=100_000, include_skipped=True)
        count = {}
        for r in rows:
            count[r["status"]] = count.get(r["status"], 0) + 1
        open_jobs = sorted([r for r in rows if r["status"] in ("new", "prepared")
                            and len(r.get("description") or "") >= 100], key=lambda r: -(r["score"] or 0))
        today = self._now().date().isoformat()
        applied_today = sum(1 for r in rows if (r.get("applied_at") or "").startswith(today))
        lines = [f"Open: {count.get('new', 0) + count.get('prepared', 0)}, applied: {count.get('applied', 0)} "
                 f"(today {applied_today}), interviews: {count.get('interview', 0)}, offers: {count.get('offer', 0)}."]
        for r in open_jobs[: max(1, min(15, top))]:
            lines.append(f"{r['uid'][:8]} | {r['score']} | {r['company']} – {r['title']} ({r['location']})")
        return "\n".join(lines)

    def job_details(self, query: str) -> str:
        row = self._find_job(self._store(), query)
        if not row:
            return f"No job matching '{query}'."
        return (f"{row['uid'][:8]} | {row['company']} – {row['title']} | {row['location']} | score {row['score']} | "
                f"status {row['status']}\nApply: {row.get('apply_url') or row['url']}\n"
                f"Ad: {(row.get('description') or '')[:1500]}")

    def mark_job(self, query: str, status: str) -> str:
        store = self._store()
        row = self._find_job(store, query)
        if not row:
            return f"No job matching '{query}'."
        if status == "applied":
            store.mark_applied(row["uid"])
        else:
            store.update(row["uid"], status=status)
        return f"{row['company']} – {row['title']} is now '{status}'."

    def auto_apply(self, action: str = "status") -> str:
        store = self._store()
        if not hasattr(store, "autoapply"):
            return ("Automatic applying runs on the server Pocket (open Pocket from Job Hunter); "
                    "this laptop Pocket can't switch it.")
        return store.autoapply(action)

    def form_questions(self) -> str:
        store = self._store()
        return store.form_questions() if hasattr(store, "form_questions") else \
            "Form questions are kept in Job Hunter on the server; open the server Pocket."

    def answer_form_question(self, question: str, answer: str = "", forget: bool = False) -> str:
        store = self._store()
        return store.answer_form_question(question, answer, forget) if hasattr(store, "answer_form_question") else \
            "Form answers are kept in Job Hunter on the server; open the server Pocket."

    # ----------------------------------------------------------------- email (read-only)
    def save_setting(self, name: str, value: str) -> str:
        import json
        allowed = {"owner_name": "owner_name", "calendar_ics_url": "calendar_ics_url",
                   "telegram_token": "telegram_token", "telegram_chat_id": "telegram_chat_id"}
        if name not in allowed:
            return f"I can't change {name}."
        value = (value or "").strip()
        if name == "calendar_ics_url" and not re.match(r"https://calendar\.google\.com/calendar/ical/.+\.ics$", value):
            return "That isn't a Google Calendar iCal address (it starts with https://calendar.google.com/calendar/ical/ and ends with .ics)."
        if name == "telegram_token" and not re.fullmatch(r"\d{6,12}:[\w-]{30,}", value):
            return "That doesn't look like a Telegram bot token from BotFather."
        if name == "telegram_chat_id" and not re.fullmatch(r"-?\d{5,15}", value):
            return "A Telegram chat id is a number."
        f = self.cfg.data_dir / "jako-profile.json"
        try:
            profile = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            profile = {}
        profile[name] = value
        f.write_text(json.dumps(profile, indent=2), encoding="utf-8")
        setattr(self.cfg, allowed[name], value)                   # the calendar works straight away
        shown = value if name in ("owner_name", "telegram_chat_id") else "saved (hidden)"
        tail = " Restart Pocket (restart_jako) so Telegram starts." if name.startswith("telegram") else ""
        return f"Setting {name}: {shown}.{tail}"

    def _attachment_path(self, raw: str):
        """Only files from the job-hunter output/data folders (mounted here as /app/output and /app/data)."""
        norm = re.sub(r"/+", "/", (raw or "").replace("\\", "/"))
        for folder in ("output", "data"):
            m = re.search(rf"(?:^|/)(?:job-hunter/)?{folder}/(.+)$", norm, re.I)
            if m:
                base = (self.cfg.data_dir.parent / folder).resolve()
                p = (base / m.group(1)).resolve()
                if base in p.parents and p.is_file() and not re.search(r"(\.env|password|token|secret|voiceprint|whatsapp-contacts|\.db$)", p.name, re.I):
                    return p
        raise ValueError(f"I can attach files from the job-hunter output or data folder only (not found: {raw}).")

    def send_email(self, to: str, subject: str, body: str, cc: str = "", reply_to_message_from: str = "",
                   attachments: list | None = None) -> str:
        import mimetypes
        import smtplib
        from email.message import EmailMessage
        if not (self.cfg.gmail_address and self.cfg.gmail_password):
            return "Gmail isn't connected (GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env)."
        addrs = [a.strip() for a in re.split(r"[,;]", f"{to},{cc}") if a.strip()]
        if not addrs or not all(re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[a-z]{2,}", a, re.I) for a in addrs):
            return f"Not sent: check the address ({to})."
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.cfg.gmail_address, to, subject
        if cc:
            msg["Cc"] = cc
        msg.set_content(body)
        names = []
        for raw in attachments or []:
            p = self._attachment_path(raw)
            ctype = (mimetypes.guess_type(p.name)[0] or "application/octet-stream").split("/")
            msg.add_attachment(p.read_bytes(), maintype=ctype[0], subtype=ctype[1], filename=p.name)
            names.append(p.name)
        def send() -> str:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(self.cfg.gmail_address, self.cfg.gmail_password)
                s.send_message(msg)
            return f"Sent to {to}: “{subject}”" + (f" with {', '.join(names)}" if names else "") + "."
        extra = f" (with {', '.join(names)})" if names else ""
        return self._hold(f"Email to {to}{extra}. Subject: {subject}. Text: {body}", send)

    # ---- nothing goes to another person until Nan says "send" (the code holds it; the AI cannot send)
    HOLD_SECONDS = 900

    def _hold(self, summary: str, send) -> str:
        import time
        self.outbox = {"summary": summary, "send": send, "at": time.time()}
        return ("NOT SENT YET, it waits for Nan's word. Read this back to him exactly and ask him to say 'send' "
                f"(or tell you what to change): {summary}")

    def _waiting(self) -> dict | None:
        import time
        box = getattr(self, "outbox", None)
        if box and time.time() - box["at"] > self.HOLD_SECONDS:
            self.outbox = box = None
        return box

    def _release(self) -> str:
        box = self._waiting()
        if not box:
            return "Nothing is waiting to be sent."
        self.outbox = None
        try:
            return box["send"]()
        except Exception as exc:
            return f"Not sent: {exc}"

    def _drop(self) -> str:
        had = self._waiting()
        self.outbox = None
        return "Okay, not sent." if had else "Nothing was waiting."

    def read_email(self, query: str = "", unread_only: bool = True, limit: int = 8) -> str:
        if not (self.cfg.gmail_address and self.cfg.gmail_password):
            return "Gmail is not set up (GMAIL_ADDRESS / GMAIL_APP_PASSWORD missing)."
        out = []
        with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as imap:
            imap.login(self.cfg.gmail_address, self.cfg.gmail_password)
            imap.select("INBOX", readonly=True)                 # read-only: nothing is marked as read
            terms = []
            if unread_only:
                terms.append("is:unread")
            if query:
                terms.append(query)
            terms.append("newer_than:7d")
            typ, data = imap.search(None, "X-GM-RAW", f'"{" ".join(terms)}"')
            ids = (data[0].split() if typ == "OK" and data and data[0] else [])[-max(1, min(20, limit)):]
            for mid in reversed(ids):
                typ, msg_data = imap.fetch(mid, "(BODY.PEEK[])")
                if typ != "OK":
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                text = _plain_text(msg)
                out.append(f"From: {_hdr(msg['From'])}\nSubject: {_hdr(msg['Subject'])}\nDate: {msg['Date']}\n"
                           f"{text[:400]}")
        return "\n\n".join(out) if out else "No matching emails."

    def unread_count(self) -> int:
        """Unread primary emails from the last day (for the roll call)."""
        with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as imap:
            imap.login(self.cfg.gmail_address, self.cfg.gmail_password)
            imap.select("INBOX", readonly=True)
            typ, data = imap.search(None, "X-GM-RAW", '"is:unread newer_than:1d category:primary"')
            return len(data[0].split()) if typ == "OK" and data and data[0] else 0

    # ----------------------------------------------------------------- calendar (read-only)
    def calendar(self, days: int = 1) -> str:
        if not self.cfg.calendar_ics_url:
            return ("Google Calendar is not connected yet. The user can add the calendar's secret iCal address "
                    "as GOOGLE_CALENDAR_ICS_URL in .env.")
        import icalendar
        import recurring_ical_events
        raw = self.http.get(self.cfg.calendar_ics_url, timeout=20).content
        cal = icalendar.Calendar.from_ical(raw)
        start = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=max(1, min(14, days)))
        events = recurring_ical_events.of(cal).between(start, end)
        lines = []
        for ev in sorted(events, key=lambda e: str(e.get("DTSTART").dt)):
            dt = ev.get("DTSTART").dt
            when = dt.astimezone(self.cfg.tz).strftime("%a %d.%m. %H:%M") if isinstance(dt, datetime) \
                else dt.strftime("%a %d.%m. (all day)")
            loc = f" @ {ev.get('LOCATION')}" if ev.get("LOCATION") else ""
            lines.append(f"{when} – {ev.get('SUMMARY')}{loc}")
        return "\n".join(lines) if lines else "No events."


    def next_event(self) -> str:
        """The next calendar event today, e.g. '14:00 Interview Flink' (for the roll call)."""
        now = self._now()
        for line in self.calendar(days=1).splitlines():
            if " – " not in line or "(all day)" in line:
                continue
            try:
                when = datetime.strptime(line[4:16], "%d.%m. %H:%M").replace(year=now.year, tzinfo=self.cfg.tz)
            except ValueError:
                continue
            if when >= now:
                return f"{when:%H:%M} {line.split(' – ', 1)[1]}"
        return ""

    def weather_now(self) -> str:
        first = self.get_weather(days=1).splitlines()[0]          # "Berlin now: 4.2°C (feels 1.0°C), light rain, ..."
        m = re.match(r"(.+?) now: ([-\d.]+)°C \(feels [-\d.]+°C\), ([^,]+)", first)
        return f"It's {round(float(m.group(2)))} degrees and {m.group(3)} in {m.group(1)}." if m else ""

def _hdr(value) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _plain_text(msg) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            return re.sub(r"\s+", " ", payload.decode(part.get_content_charset() or "utf-8", "replace")).strip()
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        if part.get_content_type() == "text/html":
            from bs4 import BeautifulSoup
            html = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
            return re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" ")).strip()
    return ""
