"""The normalised job record every collector produces."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html import unescape


def html_to_text(html: str | None) -> str:
    """Strip HTML tags and collapse whitespace (good enough for keyword matching)."""
    if not html:
        return ""
    text = unescape(html)  # Greenhouse double-encodes HTML
    text = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "\n- ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


# Words of a cookie banner, login box or site footer - what a job board shows when the ad itself didn't load.
PAGE_JUNK = re.compile(
    r"cookie|datenschutz|privacy|impressum|\bagb\b|einwilligung|consent|anmelden|log ?in|favoriten|"
    r"newsletter|partner verarbeiten|alle zulassen|accept all|terms of use|nutzungsbedingungen|"
    r"facebook|linkedin|whatsapp|xing|instagram", re.I)
# Words that every real job ad has: what you do and what they want.
AD_CONTENT = re.compile(
    r"aufgaben|anforderung|dein profil|ihr profil|was du mitbringst|was sie mitbringen|qualifikation|"
    r"kenntnisse|erfahrung|studium|abgeschlossen|verantwortung|du bringst|sie bringen|"
    r"responsibilit|requirements|qualifications|your profile|what you bring|what you.ll do|you will|"
    r"experience (?:with|in)|knowledge of|skills|degree|you have|we are looking|we.re looking|tasks", re.I)


def page_junk(text: str) -> bool:
    """True when the 'ad text' is really page clutter: many cookie / footer words and nothing about the job."""
    if not text or len(text) < 300:
        return False
    return len(PAGE_JUNK.findall(text)) >= 5 and len(AD_CONTENT.findall(text)) < 2


TITLE_STOP = re.compile(r"\b(?:m|w|d|f|x|gn|junior|senior|jr|sr|all|genders?|und|and|the|der|die|das|mit|with|for|"
                        r"für|im|in|bei|at|remote|homeoffice|vollzeit|teilzeit|festanstellung|keine|berufserfahrung|nötig|"
                        r"berlin|germany|deutschland)\b|[^\wäöüß ]", re.I)
LISTING = re.compile(r"\((?:m|w|d|f|x)\s*/\s*(?:m|w|d|f|x)\s*/\s*(?:m|w|d|f|x)\)|job melden|alle jobs|"
                     r"no result found|keine treffer|0 jobs found", re.I)


def is_snippet(text: str) -> bool:
    """Only the beginning of an ad: nothing, a few words, or a short text that breaks off with '…' (the Adzuna API
    gives about 500 characters)."""
    text = (text or "").rstrip()
    return len(text) <= 200 or (len(text) <= 700 and text.endswith(("…", "...")))


def looks_like_ad(text: str, title: str = "") -> bool:
    """Is this page text really the ad of THIS job? Not a cookie page, not a list of many jobs or an empty search
    page, it talks about the job (tasks / requirements) and names the role."""
    if not text or len(text) < 300 or page_junk(text):
        return False
    if len(LISTING.findall(text)) > 5:                      # a page with many job titles (a search result list)
        return False
    if len(AD_CONTENT.findall(text)) < 3:
        return False
    words = [w for w in TITLE_STOP.sub(" ", (title or "").lower()).split() if len(w) >= 4]
    if not words:
        return True
    low = text.lower()
    return any(w in low for w in words)


def clean_location(raw: str | None) -> str:
    """Only the place: job sites sometimes put page code or a piece of the ad into the location field,
    e.g. 'Berlin (<ul style="..."><li>In der Rolle a)' becomes 'Berlin'."""
    if not raw:
        return ""
    text = unescape(unescape(str(raw)))
    if "<" in text:                                   # everything from the first tag on is not a place
        text = text.split("<", 1)[0]
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[\s(\[{,;:|/–-]+$", "", text).strip()     # a bracket or comma left open by the cut
    if text.count("(") > text.count(")"):
        text = text[:text.rfind("(")].strip(" ,;-")
    return text


@dataclass
class Job:
    source: str                 # greenhouse | lever | ashby | personio | arbeitsagentur | email
    external_id: str            # id inside the source
    company: str
    title: str
    url: str
    location: str = ""
    description: str = ""       # plain text
    apply_url: str = ""
    posted_at: str = ""         # ISO date if known
    remote: bool = False
    extra: dict = field(default_factory=dict)

    # filled in by the filter step
    score: int = 0
    german_required: bool = False
    excluded_reason: str = ""
    matched_skills: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.location = clean_location(self.location)
        if page_junk(self.description):        # a cookie banner / site footer is not the ad: treat it as unread
            self.description = ""

    @property
    def uid(self) -> str:
        key = f"{self.source}:{self.company}:{self.external_id}".lower()
        return hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:16]   # an ID, not security

    @property
    def application_url(self) -> str:
        return self.apply_url or self.url

    def to_row(self) -> dict:
        row = asdict(self)
        row.pop("extra")
        row["uid"] = self.uid
        row["matched_skills"] = ",".join(self.matched_skills)
        row["collected_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return row
