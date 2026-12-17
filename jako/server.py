"""Pocket's laptop page and API. Only reachable from this computer (Docker maps it to 127.0.0.1)."""
from __future__ import annotations

import json
import queue
import re
import threading
import time
import logging
from pathlib import Path

import secrets

from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from .brain import ON_IT, Brain, as_text
from .team import voices
from .voice import VoiceGate, decode
from .hearing import Ears

STATIC = Path(__file__).parent / "static"


class Note(BaseModel):
    msg: str


class Ask(BaseModel):
    text: str
    lang: str | None = None          # the language the speech recogniser heard (en, de, te, hi...)


class Clip(BaseModel):
    audio: str                      # 16 kHz mono 16-bit, base64 (a few seconds, not kept)
    kind: str = "command"


class Enrol(BaseModel):
    clips: list[str]


log = logging.getLogger("jako.server")


def create_app(brain: Brain, voice: VoiceGate | None = None, ears: Ears | None = None) -> FastAPI:
    app = FastAPI(title="Pocket", docs_url=None, redoc_url=None)
    cfg = getattr(brain, "cfg", None)
    if getattr(cfg, "cloud", False):                  # on the server: only the owner, signed in via Job Hunter
        from .cloud import protect
        protect(app, cfg)
    voice = voice or VoiceGate(getattr(cfg, "data_dir", Path("data")))
    if ears is None:
        ears = Ears(getattr(cfg, "data_dir", Path("data")))
        ears.warm_up()
        ears.unload_when_idle()

    # ---- hearing: is it Nan's voice, what did he say and in which language (one call, so it's quick)
    @app.get("/api/hear")
    def hear_status():
        return {"available": ears.available(), "model": ears.model_name, "languages": ears.languages,
                "seconds": getattr(ears, "speed", None)}

    @app.post("/api/hear")
    def hear(body: Clip):
        audio = decode(body.audio[:4_000_000])
        try:
            check = voice.check(audio, body.kind)
        except Exception as exc:
            log.exception("voice check failed")
            check = {"ok": True, "score": None, "reason": f"check failed: {exc}"}
        out = {"owner": check.get("ok", True), "score": check.get("score"), "text": "", "lang": None}
        if out["owner"] and ears.available():
            try:
                out.update(ears.transcribe(audio))
            except Exception as exc:
                log.exception("speech recognition failed")
                out["error"] = str(exc)
        return out

    # ---- "Hey Pocket" on the laptop (jako/wake.py): one call = is it Nan, what did he say, and the answer
    @app.post("/api/wake")
    def wake(body: Clip, x_jako_token: str | None = Header(default=None)):
        _hands(x_jako_token)                                   # same secret as the laptop link
        heard = hear(body)
        text = (heard.get("text") or "").strip()
        if not heard.get("owner") or not text:
            return {"owner": bool(heard.get("owner")), "heard": "", "reply": ""}
        out = ask(Ask(text=text, lang=heard.get("lang")))
        spoken = " ".join(p.get("text", "") for p in out.get("parts") or []) or (out.get("reply") or "")
        return {"owner": True, "heard": text, "lang": heard.get("lang"), "reply": spoken}

    # ---- voice check: Pocket acts only on its owner's voice
    @app.get("/api/voice")
    def voice_status():
        return voice.status()

    @app.post("/api/voice/check")
    def voice_check(body: Clip):
        try:
            return voice.check(decode(body.audio[:2_000_000]), body.kind)
        except Exception as exc:
            log.exception("voice check failed")
            return {"ok": True, "score": None, "reason": f"check failed: {exc}"}

    @app.post("/api/voice/enroll")
    def voice_enroll(body: Enrol):
        if not voice.available():
            return {"ok": False, "error": "The voice model is missing. Run restart-jako.bat once to install it."}
        return voice.enroll([decode(c[:2_000_000]) for c in body.clips[:6]])

    @app.delete("/api/voice")
    def voice_forget():
        voice.forget()
        return voice.status()

    @app.get("/")
    def page():
        return FileResponse(STATIC / "index.html")

    @app.post("/api/stop")
    def stop():
        fn = getattr(brain, "stop_all", None)
        return {"text": fn() if fn else "Nothing was running."}

    @app.post("/api/ask")
    def ask(body: Ask):
        text = body.text.strip()[:2000]
        if not text:
            return {"reply": "", "parts": []}
        try:
            fn = getattr(brain, "talk_soon", None) or brain.talk
            parts = fn(text, channel="voice", lang=body.lang) if body.lang else fn(text, channel="voice")
        except Exception:
            log.exception("ask failed: %s", text[:80])
            parts = [{"who": "jako", "text": "Sorry, something went wrong on my side. Please ask me again."}]
        return {"reply": as_text(parts), "parts": parts, "lang": body.lang}

    # ---- answers that start at once: each sentence is sent the moment the AI has written it
    def _same(text: str) -> str:
        return re.sub(r"\W+", "", text or "").lower()

    def _events(text: str, lang: str | None, first: dict | None = None, slow_after: float = 20.0):
        """Server-sent events: {"say": sentence} while Pocket thinks and works, then {"done": true, "parts": [...]}.
        A part that was already spoken sentence by sentence has "spoken": true. If the listener goes away before
        the end, the result is kept for the next time the page asks (outbox), like every long job."""
        q: queue.Queue = queue.Queue()
        streamed: list[str] = []
        gone = threading.Event()

        def emit(sentence: str) -> None:
            streamed.append(sentence)
            q.put({"say": sentence})

        def run() -> None:
            try:
                fn = getattr(brain, "talk_stream", None)
                if fn:
                    parts = fn(text, emit, lang=lang)
                else:
                    parts = brain.talk(text, channel="voice", lang=lang) if lang else brain.talk(text, channel="voice")
            except Exception:
                log.exception("ask failed: %s", text[:80])
                parts = [{"who": "jako", "text": "Sorry, something went wrong on my side. Please ask me again."}]
            said = _same(" ".join(streamed))
            out = [{**p, "spoken": bool(said) and _same(p.get("text", "").split("\n---")[0]) in said} for p in parts]
            if gone.is_set():
                mem = getattr(brain, "mem", None)
                for p in out:
                    if mem is not None and not p["spoken"]:
                        mem.say_later(f"[{p['who']}|{lang}] {p['text']}" if lang else f"[{p['who']}] {p['text']}")
            q.put({"done": True, "parts": out, "reply": as_text(parts), "lang": lang})

        threading.Thread(target=run, daemon=True, name="jako-stream").start()

        def line(ev: dict) -> str:
            return "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"

        def gen():
            started, finished, told = time.time(), False, False
            try:
                if first:
                    yield line(first)
                while True:
                    try:
                        ev = q.get(timeout=2.0)
                    except queue.Empty:
                        if not told and not streamed and time.time() - started > slow_after:
                            told = True                # nothing to say yet after 20 s: tell him it is being worked on
                            short = text if len(text) < 60 else text[:57] + "..."
                            yield line({"say": ON_IT.get(lang or "", ON_IT["en"]).format(short=short), "wait": True})
                        else:
                            yield ": still working\n\n"
                        continue
                    yield line(ev)
                    if ev.get("done"):
                        finished = True
                        return
            finally:
                if not finished:
                    gone.set()

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/ask/stream")
    def ask_stream(body: Ask):
        text = body.text.strip()[:2000]
        if not text:
            return {"reply": "", "parts": []}
        return _events(text, body.lang)

    @app.post("/api/wake/stream")
    def wake_stream(body: Clip, x_jako_token: str | None = Header(default=None)):
        _hands(x_jako_token)                                   # same secret as the laptop link
        heard = hear(body)
        text = (heard.get("text") or "").strip()
        if not heard.get("owner") or not text:
            return {"owner": bool(heard.get("owner")), "heard": "", "reply": ""}
        return _events(text[:2000], heard.get("lang"), first={"owner": True, "heard": text, "lang": heard.get("lang")})

    hud = {"at": 0.0, "data": {}, "lock": threading.Lock()}

    @app.get("/api/hud")
    def hud_data():
        """Live lines for the side panels; refreshed at most once a minute (email and the laptop are slow)."""
        team_obj = getattr(brain, "team", None)
        if team_obj is None:
            return {}
        with hud["lock"]:
            if time.time() - hud["at"] > 60:
                try:
                    hud["data"] = team_obj.status_lines()
                except Exception as exc:
                    hud["data"] = {"error": str(exc)}
                hud["at"] = time.time()
            return hud["data"]

    # ---- the laptop helper (jako/hands.py on Windows) collects Laptop's jobs here
    def _hands(token: str | None):
        hands = getattr(getattr(brain, "team", None), "hands", None)
        want = getattr(getattr(brain, "cfg", None), "hands_token", "")
        if hands is None or not want or not token or not secrets.compare_digest(token, want):
            raise HTTPException(status_code=401, detail="wrong token")
        return hands

    @app.get("/api/hands/poll")
    def hands_poll(computer: str = "", x_jako_token: str | None = Header(default=None)):
        return _hands(x_jako_token).poll(computer[:80])

    @app.post("/api/hands/result")
    def hands_result(body: dict = Body(...), x_jako_token: str | None = Header(default=None)):
        _hands(x_jako_token).deliver(str(body.get("id", "")), body.get("result") or {})
        return {"ok": True}

    @app.get("/api/team")
    def team():
        return voices()

    @app.get("/api/outbox")
    def outbox():
        items = []
        for raw in brain.mem.take_outbox():
            who, text, lang = "jako", raw, None
            if raw.startswith("[") and "] " in raw:
                who, text = raw[1:raw.index("] ")], raw[raw.index("] ") + 2:]
                if "|" in who:                            # "[jako|te] ..." = said in Telugu
                    who, lang = who.split("|", 1)
            items.append({"who": who, "text": text, "lang": lang})
        return {"items": items}

    live = {"who": "jako", "state": "idle", "text": "", "at": 0.0}

    @app.post("/api/state")
    def set_state(body: dict = Body(...)):
        """The Pocket window reports who is speaking, so the live desktop can glow in that colour."""
        who = str(body.get("who", "jako"))
        live.update(who=who if who in voices() else "jako", state=str(body.get("state", "idle"))[:20],
                    text=str(body.get("text", ""))[:300], at=time.time())
        return {"ok": True}

    @app.get("/api/state")
    def get_state():
        return live

    @app.get("/desktop")
    def desktop():
        return FileResponse(STATIC / "index.html")

    # ---- optional background video: put background.mp4 (or .webm) in the data folder
    def _bg_video():
        folder = Path(getattr(cfg, "data_dir", Path("data")))
        for name in ("background.mp4", "background.webm"):
            if (folder / name).is_file():
                return folder / name
        return None

    @app.get("/api/background")
    def background_info():
        return {"video": _bg_video() is not None}

    @app.post("/api/log")
    def window_log(body: Note):                    # what the window hears and does, for finding problems
        log.info("Window: %s", body.msg[:300].replace("\n", " "))
        return {"ok": True}

    @app.get("/three.min.js")
    def three():                                   # the 3D library for Pocket's face, served locally (works offline)
        return FileResponse(STATIC / "three.min.js", media_type="application/javascript",
                            headers={"Cache-Control": "max-age=604800"})

    @app.get("/background-video")
    def background_video():
        f = _bg_video()
        if f is None:
            raise HTTPException(404, "No background video")
        return FileResponse(f, media_type="video/webm" if f.suffix == ".webm" else "video/mp4")

    @app.get("/api/version")
    def version():
        return {"version": int((STATIC / "index.html").stat().st_mtime)}

    @app.get("/api/health")
    def health():
        return {"ok": True}

    # ---- the installable app (home screen on phone and laptop) and its push notifications
    APP_FILES = {"manifest.webmanifest": "application/manifest+json", "sw.js": "application/javascript",
                 "icon-192.png": "image/png", "icon-512.png": "image/png", "icon-maskable.png": "image/png",
                 "apple-touch-icon.png": "image/png"}

    @app.get("/{name}", include_in_schema=False)
    def app_file(name: str):
        if name not in APP_FILES:
            raise HTTPException(404, "not found")
        headers = {"Cache-Control": "no-cache"} if name in ("sw.js", "manifest.webmanifest") else {"Cache-Control": "max-age=86400"}
        if name == "sw.js":
            headers["Service-Worker-Allowed"] = "/"
        return FileResponse(STATIC / name, media_type=APP_FILES[name], headers=headers)

    def _push_owner():
        """(engine, box, owner id) on the server; None on the laptop (no push there)."""
        if not getattr(cfg, "cloud", False) or not getattr(cfg, "jobs_owner_id", ""):
            return None
        from jobhunter.multiuser.security import SecretBox
        from .cloud import _engine
        return _engine(), SecretBox(), cfg.jobs_owner_id

    @app.get("/api/push/key")
    def push_key():
        owner = _push_owner()
        if owner is None:
            return {"key": ""}
        from jobhunter.multiuser.push import vapid_keys
        return {"key": vapid_keys(owner[0], owner[1])[1]}

    @app.post("/api/push/subscribe")
    def push_subscribe(body: dict = Body(...)):
        owner = _push_owner()
        if owner is None:
            raise HTTPException(400, "Notifications work on the server version of Pocket.")
        from jobhunter.multiuser.push import send, subscribe
        try:
            subscribe(owner[0], owner[1], owner[2], body.get("subscription") or {}, str(body.get("device", ""))[:32])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        n = send(owner[0], owner[1], owner[2], "Pocket", "Notifications are on. Pocket's reports will come here.", "/")
        return {"ok": True, "sent": n}

    return app
