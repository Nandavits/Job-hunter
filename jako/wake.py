"""Pocket's wake word on the laptop: "Hey Pocket ..." works at any time, without a browser page.

How it works (python -m jako.wake, started by jako-laptop-link.bat next to the laptop link):
- A tiny keyword model (sherpa-onnx, about 5 MB, runs on this computer) listens for "Hey Pocket" / "Hi Pocket" /
  "Okay Pocket". Until it hears that, NOTHING is recorded, kept or sent anywhere.
- After the wake word it records what you say until you stop talking (at most 15 seconds), sends only that clip
  to your Pocket, and speaks the answer. Pocket checks that it is your voice (if you set that up), writes down
  what you said and does it.
- The answer is spoken sentence by sentence while Pocket is still thinking and working, so it starts at once.
- Say "Hey Pocket" while it is speaking and it stops talking and listens to you ("Hey Pocket, stop").
- For a few seconds after the answer you can go on talking without the wake word ("send", "yes", a follow-up).

Settings (.env): JAKO_WAKE=off turns it off · JAKO_WAKE_SENSITIVITY=low|normal|high · JAKO_WAKE_VOICE=off (no
spoken answers). The model comes once from the sherpa-onnx project's releases on GitHub and is checked against
a fixed fingerprint before it is used.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import subprocess  # nosec B404 - fixed PowerShell call to speak text
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("jako.wake")
ROOT = Path(__file__).resolve().parent.parent
RATE = 16000
BLOCK = 1600                                   # 0.1 s
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
             "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2")
MODEL_SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
MODEL_DIR = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
PARTS = {"tokens": "tokens.txt", "encoder": "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
         "decoder": "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
         "joiner": "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"}
# "Hey Pocket" in the model's word pieces (plus what people say instead)
PHRASES = ["▁HE Y ▁PO CK ET", "▁HI ▁PO CK ET", "▁OKAY ▁PO CK ET"]
SENSITIVITY = {"low": (1.5, 0.25), "normal": (2.5, 0.10), "high": (3.0, 0.06)}      # (boost, threshold)
MAX_SECONDS, QUIET_SECONDS, FOLLOW_UP_SECONDS = 15.0, 1.0, 7.0


def model_files(data_dir: Path, fetch=None) -> dict:
    """Paths of the keyword model, downloading it once (checked against MODEL_SHA256)."""
    home = Path(data_dir) / "wake"
    paths = {k: home / MODEL_DIR / v for k, v in PARTS.items()}
    if all(p.exists() for p in paths.values()):
        return paths
    home.mkdir(parents=True, exist_ok=True)
    archive = home / "model.tar.bz2"
    blob = (fetch or _download)(MODEL_URL)
    if hashlib.sha256(blob).hexdigest() != MODEL_SHA256:
        raise RuntimeError("The wake-word model download does not match its fingerprint: not used.")
    archive.write_bytes(blob)
    with tarfile.open(archive, "r:bz2") as tar:
        wanted = {f"{MODEL_DIR}/{v}" for v in PARTS.values()}
        for member in tar.getmembers():
            if member.name in wanted and member.isfile():          # only the four known files, flat names
                target = home / MODEL_DIR / Path(member.name).name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(member).read())
    archive.unlink(missing_ok=True)
    return paths


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:  # nosec B310 - fixed https address above
        return r.read()


def make_spotter(paths: dict, sensitivity: str = "normal"):
    import sherpa_onnx
    boost, threshold = SENSITIVITY.get(sensitivity, SENSITIVITY["normal"])
    words = paths["tokens"].parent / "pocket-keywords.txt"
    words.write_text("".join(f"{p} :{boost} #{threshold} @HEY_POCKET\n" for p in PHRASES), encoding="utf-8")
    return sherpa_onnx.KeywordSpotter(
        tokens=str(paths["tokens"]), encoder=str(paths["encoder"]), decoder=str(paths["decoder"]),
        joiner=str(paths["joiner"]), num_threads=1, keywords_file=str(words), keywords_score=boost,
        keywords_threshold=threshold, provider="cpu")


class Wake:
    """Feeds 0.1 s blocks of sound in; calls on_command(samples) with what was said after the wake word."""

    def __init__(self, spotter, on_command, on_wake=None, clock=time.monotonic):
        self.spotter, self.on_command, self.on_wake, self.clock = spotter, on_command, on_wake, clock
        self.stream = spotter.create_stream()
        self.mode = "idle"                       # idle -> command -> idle ; follow = command without the wake word
        self.clip, self.quiet, self.spoke = [], 0.0, False
        self.noise = 0.005                        # running level of the room, to tell speech from silence
        self.follow_until = 0.0
        self.muted_until = 0.0                    # while Pocket itself is speaking
        self.recent = []                          # the last half second, so the first word after "Hey Pocket" is kept
        try:                                      # on_wake(interrupted) or the older on_wake()
            import inspect
            self.wants_flag = bool(on_wake) and len(inspect.signature(on_wake).parameters) >= 1
        except (TypeError, ValueError):
            self.wants_flag = False

    def mute(self, seconds: float) -> None:
        self.muted_until = self.clock() + seconds

    def follow_up(self, seconds: float = FOLLOW_UP_SECONDS) -> None:
        self.follow_until = self.clock() + seconds

    def _loud(self, block) -> bool:
        import numpy as np
        level = float(np.sqrt(np.mean(block * block))) if len(block) else 0.0
        if self.mode == "idle" and level < self.noise * 3:
            self.noise = 0.95 * self.noise + 0.05 * max(level, 0.0005)
        return level > max(self.noise * 3.0, 0.012)

    def feed(self, block) -> None:
        speaking = self.clock() < self.muted_until
        if speaking and self.mode != "idle":
            return
        if self.mode == "idle":
            loud = False if speaking else self._loud(block)          # Pocket's own voice is not a follow-up
            if self.clock() < self.follow_until and loud:            # follow-up without the wake word
                self._start(block)
                return
            self.recent = (self.recent + [block])[-5:]
            self.stream.accept_waveform(RATE, block)
            while self.spotter.is_ready(self.stream):
                self.spotter.decode_stream(self.stream)
                if self.spotter.get_result(self.stream):
                    self.spotter.reset_stream(self.stream)
                    self.muted_until = 0.0
                    if self.on_wake:
                        self.on_wake(speaking) if self.wants_flag else self.on_wake()
                    self._start(None)
                    self.clip = [] if speaking else list(self.recent)    # not Pocket's own last words
                    self.recent = []
                    return
            return
        self.clip.append(block)
        loud = self._loud(block)
        self.spoke = self.spoke or loud
        self.quiet = 0.0 if loud else self.quiet + len(block) / RATE
        seconds = sum(len(b) for b in self.clip) / RATE
        done = (self.spoke and self.quiet >= QUIET_SECONDS) or seconds >= MAX_SECONDS \
            or (not self.spoke and seconds >= 5.0)                   # woke up, nothing said
        if done:
            import numpy as np
            clip, spoke = np.concatenate(self.clip), self.spoke
            self.mode, self.clip = "idle", []
            self.stream = self.spotter.create_stream()
            if spoke:
                self.on_command(clip)

    def _start(self, block) -> None:
        self.mode, self.quiet, self.spoke = "command", 0.0, block is not None
        self.clip = [block] if block is not None else []
        self.follow_until = 0.0


def to_b64(samples) -> str:
    import numpy as np
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    return base64.b64encode(pcm).decode()


def ask_pocket(base: str, token: str, samples, opener=None) -> dict:
    """Send the clip to Pocket; get back what was heard and the answer."""
    body = json.dumps({"audio": to_b64(samples)}).encode()
    req = urllib.request.Request(f"{base}/api/wake", data=body, method="POST",
                                 headers={"X-Jako-Token": token, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=180) as r:  # nosec B310 - the user's own Pocket address
        return json.loads(r.read() or b"{}")


def ask_pocket_stream(base: str, token: str, samples, opener=None):
    """Send the clip; yields what comes back while Pocket works: {"heard"}, {"say": sentence}..., {"done", "parts"}.
    An older Pocket (or "not your voice") answers in one piece: that is yielded as it is."""
    body = json.dumps({"audio": to_b64(samples)}).encode()
    req = urllib.request.Request(f"{base}/api/wake/stream", data=body, method="POST",
                                 headers={"X-Jako-Token": token, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=180) as r:  # nosec B310 - the user's own Pocket address
        if "event-stream" not in (r.headers.get("Content-Type") or ""):
            yield json.loads(r.read() or b"{}")
            return
        for raw in r:
            row = raw.decode("utf-8", "ignore").strip()
            if row.startswith("data:"):
                try:
                    yield json.loads(row[5:])
                except ValueError:
                    continue


STOP_MARK = "\x01stop"
SPEAKER = ("[Console]::InputEncoding = [Text.Encoding]::UTF8; Add-Type -AssemblyName System.Speech; "
           "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Rate = 1; "
           "while (($l = [Console]::In.ReadLine()) -ne $null) { "
           "if ($l -eq ([string][char]1 + 'stop')) { $s.SpeakAsyncCancelAll() } elseif ($l) { [void]$s.SpeakAsync($l) } }")


class Voice:
    """The Windows voice, kept open: sentences are spoken one after the other as they arrive, and stop() cuts it
    off at once. `until` is about when it will have finished (the microphone ignores Pocket's own voice till then)."""

    def __init__(self, start=None, clock=time.monotonic):
        self.start, self.clock, self.proc, self.until = start or self._start, clock, None, 0.0
        self.lock = threading.Lock()
        self.off = sys.platform != "win32" or os.environ.get("JAKO_WAKE_VOICE", "").lower() == "off"

    def _start(self):
        # stdout/stderr must be given: the listener runs without a console (pythonw), and Windows refuses to
        # start a program with the missing ones ("WinError 50")
        return subprocess.Popen(["powershell", "-NoProfile", "-Command", SPEAKER], stdin=subprocess.PIPE,  # nosec B603 B607
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _line(self, text: str) -> bool:
        with self.lock:
            for _ in range(2):                             # start it (again) when it is not running
                try:
                    if self.proc is None or self.proc.poll() is not None:
                        self.proc = self.start()
                    self.proc.stdin.write((text + "\n").encode("utf-8", "ignore"))   # through stdin, never the command line
                    self.proc.stdin.flush()
                    return True
                except (OSError, ValueError) as exc:
                    log.warning("Could not speak: %s", exc)
                    self.proc = None
        return False

    def say(self, text: str) -> float:
        """Queue one sentence. Returns the seconds until everything queued has been spoken."""
        text = " ".join(str(text or "").replace("\x01", " ").split())[:900]
        if not text or self.off or not self._line(text):
            return max(0.0, self.until - self.clock())
        self.until = max(self.until, self.clock() + 0.4) + len(text) / 14.0
        return self.until - self.clock()

    def stop(self) -> None:
        self.until = 0.0
        if not self.off and self.proc is not None:
            self._line(STOP_MARK)


def beep(up: bool = True) -> None:
    if sys.platform == "win32":
        try:
            import winsound
            winsound.Beep(880 if up else 520, 110)
        except Exception:  # nosec B110 - a missing beep must never stop listening
            pass


class Talker:
    """Takes the commands one at a time, sends each to Pocket and speaks the answer while it comes in.
    interrupt() (the user said "Hey Pocket" again) silences the answer that is being spoken."""

    def __init__(self, wake, voice, ask, sound=None):
        self.wake, self.voice, self.ask, self.sound = wake, voice, ask, sound or (lambda up: None)
        self.turn = 0

    def interrupt(self) -> None:
        self.turn += 1
        self.voice.stop()

    def _say(self, text: str, turn: int) -> None:
        if text and turn == self.turn:
            left = self.voice.say(text)
            self.wake.mute(left)
            self.wake.follow_up(left + FOLLOW_UP_SECONDS)

    def handle(self, clip) -> None:
        self.turn += 1
        turn = self.turn
        self.sound(False)
        try:
            for ev in self.ask(clip):
                if turn != self.turn:
                    return                                 # interrupted: the rest of this answer is not spoken
                if ev.get("owner") is False:
                    return                                 # not your voice: stay quiet
                if "heard" in ev:
                    log.info("Heard: %s", str(ev.get("heard"))[:120])
                if ev.get("say"):
                    self._say(ev["say"], turn)
                elif ev.get("done"):
                    log.info("Answered: %s", " | ".join(str(p.get("text"))[:160] for p in ev.get("parts") or []))
                    for p in ev.get("parts") or []:        # what was not spoken sentence by sentence
                        if not p.get("spoken"):
                            self._say((p.get("text") or "").split("\n---")[0], turn)
                elif "reply" in ev:                        # an older Pocket: the whole answer at once
                    self._say(ev.get("reply") or "", turn)
        except Exception as exc:
            log.warning("Pocket did not answer: %s", exc)
            self._say("I can't reach Pocket right now.", turn)


def run(base: str, token: str, data_dir: Path) -> None:
    import numpy as np
    import sounddevice as sd
    spotter = make_spotter(model_files(data_dir), os.environ.get("JAKO_WAKE_SENSITIVITY", "normal").lower())
    jobs: list = []
    voice = Voice()

    def on_wake(interrupted: bool) -> None:
        log.info("Woke up%s.", " (while speaking: stopped talking)" if interrupted else "")
        if interrupted:
            talker.interrupt()
        beep(True)

    def on_command(clip) -> None:
        log.info("Command recorded (%.1f s): sending it to Pocket.", len(clip) / RATE)
        jobs.append(clip)

    wake = Wake(spotter, on_command, on_wake=on_wake)
    talker = Talker(wake, voice, lambda clip: ask_pocket_stream(base, token, clip), sound=beep)

    def worker() -> None:
        while True:
            if not jobs:
                time.sleep(0.05)
                continue
            # each command on its own, so "Hey Pocket, stop" gets through while an earlier task is still running
            threading.Thread(target=talker.handle, args=(jobs.pop(0),), daemon=True).start()

    threading.Thread(target=worker, daemon=True).start()

    level = {"peak": 0.0, "blocks": 0}

    def audio(indata, frames, when, status) -> None:
        block = np.asarray(indata[:, 0], dtype=np.float32).copy()
        level["peak"], level["blocks"] = max(level["peak"], float(np.abs(block).max()) if len(block) else 0.0), level["blocks"] + 1
        try:
            wake.feed(block)
        except Exception:
            log.exception("listening failed on a block of sound")

    log.info("Listening for 'Hey Pocket' (nothing is recorded until you say it).")
    try:
        log.info("Microphone: %s", sd.query_devices(kind="input").get("name"))
    except Exception as exc:
        log.info("Microphone: unknown (%s)", exc)
    with sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=audio):
        while True:
            time.sleep(60)                                # once a minute: is sound arriving at all? (levels only)
            log.info("Still listening: %d blocks of sound, loudest %.3f (speech is about 0.05 or more), state %s.",
                     level["blocks"], level["peak"], wake.mode)
            level["peak"], level["blocks"] = 0.0, 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.FileHandler(ROOT / "logs" / "jako-wake-run.log", encoding="utf-8")]
                        if (ROOT / "logs").exists() else None)
    if os.environ.get("JAKO_WAKE", "").lower() == "off":
        raise SystemExit("Wake word is switched off (JAKO_WAKE=off).")
    from .hands import cloud_link, read_token
    base, token = cloud_link() or (os.environ.get("JAKO_URL", "http://127.0.0.1:8765"), read_token())
    if len(token) < 16:
        raise SystemExit("JAKO_HANDS_TOKEN is missing in .env. start-jako.bat creates one.")
    while True:
        try:
            run(base.rstrip("/"), token, ROOT / "data")
        except Exception as exc:                           # no microphone, model not downloaded yet, ...
            log.warning("Wake word stopped (%s); trying again in a minute.", exc)
            time.sleep(60)


if __name__ == "__main__":
    main()
