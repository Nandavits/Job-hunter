"""Shared HTTP session and helpers for collectors."""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import contextmanager

import requests

log = logging.getLogger("jobhunter")

USER_AGENT = "job-hunter/0.1 (personal job search; reads public job-board APIs)"


_RUN = {"cache": None, "lock": threading.Lock()}
MAX_CACHED = 20_000_000                     # bytes per answer; bigger ones are not kept


class CachingSession(requests.Session):
    """A normal session. Inside shared_reads() the same request (same address, parameters and body) is sent
    only once per job search: Germany and India read the same careers sites, and the second country gets the
    answer the first one already received."""

    def request(self, method, url, *args, **kw):
        cache = _RUN["cache"]
        if cache is None or str(method).upper() not in ("GET", "POST") or args:
            return super().request(method, url, *args, **kw)
        key = json.dumps([str(method).upper(), url, kw.get("params"), kw.get("json"), kw.get("data"),
                          dict(kw.get("headers") or {})], sort_keys=True, default=str)
        with _RUN["lock"]:
            hit = cache.get(key)
        if hit is not None:
            return hit
        resp = super().request(method, url, **kw)
        if 200 <= resp.status_code < 300 and len(resp.content) <= MAX_CACHED:
            with _RUN["lock"]:
                cache[key] = resp
        return resp


@contextmanager
def shared_reads():
    """One job search: identical requests are answered from memory after the first time; forgotten afterwards."""
    _RUN["cache"] = {}
    try:
        yield
    finally:
        _RUN["cache"] = None


def make_session() -> requests.Session:
    session = CachingSession()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return session


def get(session, url: str, *, params=None, headers=None, retries: int = 2, timeout: int = 20):
    """GET with small retry/backoff. Returns the response or None on 404 / repeated failure."""
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            log.warning("Request failed (%s): %s", url, exc)
        else:
            if resp.status_code == 404:
                return None
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                log.warning("HTTP %s from %s: %s", resp.status_code, url, resp.text[:200])
                return None
            if resp.status_code == 429 or resp.status_code >= 500:
                log.warning("HTTP %s from %s, retrying", resp.status_code, url)
            else:
                resp.raise_for_status()
                return resp
        time.sleep(1.5 * (attempt + 1))
    return None
