"""Error emails: when something goes wrong, Job Hunter tells you by email (GMAIL_ADDRESS in .env).

Sent for: a job search run that fails or gets stuck, the AI key running out of credit or not being accepted,
and the social reader stopping at a login or security check. The same problem is emailed at most once every
12 hours (data/alerts-sent.json), so a problem that lasts does not flood your inbox.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os

log = logging.getLogger("jobhunter")
QUIET_HOURS = 12
FILE = None          # tests point this elsewhere


def _path():
    from pathlib import Path
    if FILE:
        return Path(FILE)
    from .config import DATA_DIR
    return DATA_DIR / "alerts-sent.json"


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if value:
        return value.strip()
    try:
        from .config import load_settings
        return (load_settings().env(name) or "").strip()
    except Exception:
        return ""


def problem(kind: str, subject: str, detail: str = "", send=None) -> bool:
    """Email one problem (kind = what it is about). Returns True if an email went out."""
    try:
        sent = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sent = {}
    now = dt.datetime.now()
    last = sent.get(kind)
    if last:
        try:
            if now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=QUIET_HOURS):
                return False
        except ValueError:
            pass
    text = (f"{subject}\n\n{detail.strip()}\n\nJob Hunter keeps running. This email is sent at most once every "
            f"{QUIET_HOURS} hours for the same problem.\n")
    html_body = "<p><b>" + subject + "</b></p><pre style='white-space:pre-wrap'>" + \
        detail.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"
    try:
        if send is None:
            from .notify import send_email
            ok = send_email(_env("GMAIL_ADDRESS"), _env("GMAIL_APP_PASSWORD"), f"Job Hunter problem: {subject}",
                            text, html_body)
        else:
            ok = send(subject, text)
    except Exception as exc:
        log.info("Problem email not sent: %s", exc)
        return False
    if ok:
        sent[kind] = now.isoformat(timespec="seconds")
        try:
            _path().parent.mkdir(parents=True, exist_ok=True)
            _path().write_text(json.dumps(sent, indent=1), encoding="utf-8")
        except OSError:
            pass
    return bool(ok)
