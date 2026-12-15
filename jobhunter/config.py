"""Loading of config.yaml, profile.yaml and environment variables."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Web app: every user has their own folder (JOBHUNTER_HOME) with config/, data/, output/ and .env.
HOME = Path(os.environ["JOBHUNTER_HOME"]) if os.environ.get("JOBHUNTER_HOME") else None
EXAMPLES_DIR = ROOT / "config"                     # config.example.yaml, profile.example.yaml
CONFIG_DIR = HOME / "config" if HOME else ROOT / "config"
DATA_DIR = Path(os.environ.get("JOBHUNTER_DATA_DIR", (HOME or ROOT) / "data"))
OUTPUT_DIR = Path(os.environ.get("JOBHUNTER_OUTPUT_DIR", (HOME or ROOT) / "output"))


def _load_dotenv() -> None:
    """Read .env on every run, so a new key or password works without restarting anything.
    Values in .env win, except DATABASE_URL when it is already set (Docker and apply.bat set their own)."""
    try:
        from dotenv import dotenv_values
    except ImportError:  # optional dependency
        return
    path = (HOME or ROOT) / ".env"
    if not path.is_file():
        return
    for key, value in dotenv_values(path).items():
        if value is None or (key == "DATABASE_URL" and os.environ.get(key)):
            continue
        if value.strip() or key not in os.environ:
            os.environ[key] = value
    _key_alias()


def _key_alias() -> None:
    """A Google AI Studio key may also be put in GEMINI_API_KEY (or GOOGLE_API_KEY): it is used when
    ANTHROPIC_API_KEY is empty, so the rest of Job Hunter only ever reads ANTHROPIC_API_KEY."""
    if (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
        return
    for alias in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if (os.environ.get(alias) or "").strip():
            os.environ["ANTHROPIC_API_KEY"] = os.environ[alias].strip()
            return


def _read_yaml(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.exists():
        example = CONFIG_DIR / name.replace(".yaml", ".example.yaml")
        if not example.exists():
            example = EXAMPLES_DIR / name.replace(".yaml", ".example.yaml")
        if not example.exists():
            raise FileNotFoundError(f"Missing {path}")
        path = example
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        return yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise SystemExit(settings_file_error(path, text, exc)) from None


def settings_file_error(path: Path, text: str, exc: Exception) -> str:
    """A plain explanation of a typing mistake in profile.yaml / config.yaml, instead of a long traceback."""
    mark = getattr(exc, "context_mark", None) or getattr(exc, "problem_mark", None)
    lines = text.splitlines()
    msg = [f"\nThere is a typing mistake in {path.name} ({path})."]
    if mark is not None:
        n = mark.line + 1
        shown = lines[mark.line] if mark.line < len(lines) else ""
        msg += [f"Look at line {n}:", f"    {shown}"]
    msg += ["Every line needs a label, a colon and a space, then the value, for example:",
            "    github: https://github.com/yourname",
            "Keep the spaces at the start of each line exactly as in the example file. If you have no value,",
            'write two quotes:  github: ""',
            "Fix the line in Notepad, save, and run the program again."]
    return "\n".join(msg)


def _skill_names(entry) -> list[str]:
    """'ETL/ELT pipelines' -> ['etl', 'elt'];  'SQL (advanced)' -> ['sql'];  'Apache Airflow' -> ['airflow']."""
    text = re.sub(r"\([^)]*\)?|\)", " ", str(entry).lower())
    names = []
    for part in re.split(r"[/,;&]|\band\b", text):
        part = re.sub(r"^\s*apache\s+", "", part)
        part = re.sub(r"\s+(?:pipelines?|tools?|basics|fundamentals)\s*$", "", part)
        part = re.sub(r"\s+", " ", part).strip(" .-:")
        if len(part) >= 2 and len(part.split()) <= 3:
            names.append(part)
    return names


def effective_skills(config_skills: dict, profile: dict) -> dict:
    """Skills used for the match score: the ones in profile.yaml, plus the config.yaml ones.

    config.example.yaml ships with an example skill list. If config.yaml still has exactly that list,
    only the example skills that also appear somewhere in your profile are kept, so the score
    reflects your own CV and not the example.
    """
    skills: dict[str, int] = {}
    groups = profile.get("skills") or {}
    entries = [e for v in groups.values() for e in (v if isinstance(v, list) else [v])] \
        if isinstance(groups, dict) else list(groups)
    for entry in entries:
        for name in _skill_names(entry):
            skills.setdefault(name, 2)
    config_skills = {str(k).lower(): v for k, v in (config_skills or {}).items()}
    if config_skills and config_skills == _example_skills() and skills:
        profile_text = str({k: v for k, v in profile.items() if k != "similar_tools"}).lower()
        config_skills = {k: v for k, v in config_skills.items() if k in profile_text}
    for name, weight in config_skills.items():
        skills[name] = weight
    return skills


def _example_list(key: str) -> list:
    try:
        example = yaml.safe_load((EXAMPLES_DIR / "config.example.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    return list((example.get("search") or {}).get(key) or [])


def _example_skills() -> dict:
    try:
        example = yaml.safe_load((EXAMPLES_DIR / "config.example.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return {str(k).lower(): v for k, v in ((example.get("search") or {}).get("skills") or {}).items()}


def normalize_profile(profile: dict) -> dict:
    """Make a hand-written profile safe to use: every experience/project entry gets a list of bullets, each
    {"text": ...} (a missing list, one string, or plain strings are all accepted). Changes the dict in place."""
    if not isinstance(profile, dict):
        return profile
    for key in ("experience", "projects"):
        entries = profile.get(key)
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict):
                continue
            raw = e.get("bullets")
            if raw is None:
                raw = [e["description"]] if isinstance(e.get("description"), str) and e["description"].strip() else []
            elif isinstance(raw, str):
                raw = [raw]
            elif not isinstance(raw, list):
                raw = []
            bullets = []
            for b in raw:
                if isinstance(b, dict) and str(b.get("text") or "").strip():
                    bullets.append(b)
                elif isinstance(b, (str, int, float)) and str(b).strip():
                    bullets.append({"text": str(b).strip()})
            e["bullets"] = bullets
    profile["skills"] = normalize_skills(profile.get("skills"))
    return profile


def normalize_skills(skills) -> dict:
    """Skills as {group: [skill, ...]}. Also accepted: a plain list ("skills: [Python, SQL]"), one comma
    string, or a group whose value is a comma string or a single word."""
    def as_list(v) -> list:
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        if isinstance(v, (list, tuple)):
            out = []
            for x in v:
                if isinstance(x, dict):                   # e.g. {name: Python, level: ...}
                    x = x.get("name") or x.get("skill") or ""
                if str(x).strip():
                    out.append(str(x).strip())
            return out
        if v is None:
            return []
        return [str(v).strip()] if str(v).strip() else []
    if isinstance(skills, dict):
        return {str(k): as_list(v) for k, v in skills.items() if as_list(v)}
    items = as_list(skills)
    return {"Skills": items} if items else {}


@dataclass
class Settings:
    config: dict
    profile: dict

    def __post_init__(self):
        normalize_profile(self.profile)

    def _from_profile(self) -> dict | None:
        """The search worked out from profile.yaml, when config.yaml does not set its own (see searchplan)."""
        from .searchplan import plan, uses_profile
        search = self.config.get("search", {}) or {}
        if not self.profile or not uses_profile(search, _example_list("title_keywords")):
            return None
        found = plan(self.profile)
        return found if found["title_keywords"] else None

    @property
    def search(self) -> dict:
        search = dict(self.config.get("search", {}))
        mine = self._from_profile()
        if mine:
            search["title_keywords"] = mine["title_keywords"]
            search["skills"] = {}           # skills in config.yaml may be someone else's: use only yours
        search["skills"] = effective_skills(search.get("skills") or {}, self.profile)
        return search

    @property
    def sources(self) -> dict:
        sources = dict(self.config.get("sources", {}))
        mine = self._from_profile()
        if mine and mine["queries"] and isinstance(sources.get("arbeitsagentur"), dict):
            sources["arbeitsagentur"] = {**sources["arbeitsagentur"], "queries": mine["queries"]}
        return sources

    def env(self, key: str, default: str = "") -> str:
        value = (os.environ.get(key, default) or default).strip().strip('"').strip("'")
        if "APP_PASSWORD" in key:
            value = value.replace(" ", "")  # Google shows app passwords as "abcd efgh ijkl mnop"
        return value

    def mail_accounts(self) -> list[tuple[str, str]]:
        """Gmail accounts whose job alerts and application replies are read: GMAIL_ADDRESS (+ _APP_PASSWORD),
        and optionally GMAIL_ADDRESS_2 / GMAIL_APP_PASSWORD_2 and GMAIL_ADDRESS_3 / GMAIL_APP_PASSWORD_3."""
        out = []
        for suffix in ("", "_2", "_3"):
            address, password = self.env(f"GMAIL_ADDRESS{suffix}"), self.env(f"GMAIL_APP_PASSWORD{suffix}")
            if address and password and address.lower() not in {a.lower() for a, _ in out}:
                out.append((address, password))
        return out

    @property
    def database_url(self) -> str:
        """The job list. Terminal, dashboard and Docker must use the SAME one: Docker's database when it is
        running on this computer (port 5433), otherwise the file data/jobs.db."""
        url = self.env("DATABASE_URL")
        if HOME:                                   # web app user: always their own job list file
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            return url if url and url.startswith("sqlite") else f"sqlite:///{DATA_DIR / 'jobs.db'}"
        if url and not (url.endswith("@127.0.0.1:5433/jobhunter") and not docker_db_running()):
            return url
        if docker_db_running():
            return DOCKER_DB
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{DATA_DIR / 'jobs.db'}"


DOCKER_DB = "postgresql+psycopg://jobhunter:jobhunter@127.0.0.1:5433/jobhunter"


def docker_db_running(timeout: float = 0.5) -> bool:
    """Is Job Hunter's Docker database reachable on this computer?"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 5433), timeout=timeout):
            return True
    except OSError:
        return False


def load_settings(config: dict | None = None, profile: dict | None = None) -> Settings:
    _load_dotenv()
    return Settings(
        config=config if config is not None else _read_yaml("config.yaml"),
        profile=profile if profile is not None else _read_yaml("profile.yaml"),
    )
