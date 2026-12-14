"""Pocket's ears: turns what Nan said into text and tells which language it was (English, German, Telugu, Hindi...).

Uses Whisper (faster-whisper, runs on this computer, nothing is sent anywhere, no audio is kept). The browser's own
speech recognition only understands the one language picked in the window, so Pocket uses it just to notice
"Hey Pocket"; the actual command is transcribed here.

Settings (.env, optional):
  JAKO_STT_MODEL   base (default, fast) | small (better for Telugu/Hindi, slower, ~1 GB memory) | tiny
  JAKO_LANGUAGES   languages Nan speaks, e.g. "en,de,te,hi" (default). Whisper picks among these only.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger("jako")

RATE = 16000


class Ears:
    def __init__(self, data_dir: Path, model_name: str | None = None, languages: str | None = None, model=None):
        self.dir = Path(data_dir) / "whisper"
        self.model_name = model_name or os.environ.get("JAKO_STT_MODEL", "base")
        self.languages = [x.strip() for x in (languages or os.environ.get("JAKO_LANGUAGES", "en,de,te,hi")).split(",")
                          if x.strip()]
        self._model = model                         # tests pass a fake
        self._lock = threading.Lock()
        self.error = ""
        self.speed = None                           # seconds the last warm-up took (shown in /api/hear)
        self.last_used = time.time()
        self.idle_unload = float(os.environ.get("JAKO_STT_IDLE_MIN", "20")) * 60

    # ------------------------------------------------------------------ the model
    def _load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from faster_whisper import WhisperModel
                    t = time.time()
                    threads = max(1, min(8, os.cpu_count() or 2))
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                               cpu_threads=threads, download_root=str(self.dir))
                    log.info("Speech recognition ready (Whisper %s, %.1fs)", self.model_name, time.time() - t)
        return self._model

    def warm_up(self) -> None:
        """Load the model in the background at start, so the first question isn't slow."""
        def run():
            try:
                self._load()
                sample = self.dir / "warmup.raw"          # a short spoken sentence: also measures the speed here
                audio = (np.frombuffer(sample.read_bytes(), dtype="<i2").astype(np.float32) / 32768.0
                         if sample.is_file() else np.zeros(RATE // 2, dtype=np.float32))
                for n in (1, 2):                            # the second run shows the normal speed
                    out = self.transcribe(audio)
                    log.info("Speech recognition warm-up %d: %.1fs for %.1fs of speech", n, out["seconds"], len(audio) / RATE)
                    self.speed = out["seconds"]
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                log.warning("Speech recognition not available: %s", self.error)
        threading.Thread(target=run, daemon=True, name="jako-ears").start()

    def unload_when_idle(self) -> None:
        """Free the model's memory (~300 MB) after a while without use; it loads again when needed."""
        def run():
            while True:
                time.sleep(60)
                if self._model is not None and time.time() - self.last_used > self.idle_unload:
                    with self._lock:
                        self._model = None
                    import gc
                    gc.collect()
                    log.info("Speech recognition unloaded after %d idle minutes (frees memory)", self.idle_unload // 60)
        threading.Thread(target=run, daemon=True, name="jako-ears-idle").start()

    def available(self) -> bool:
        return not self.error

    # ------------------------------------------------------------------ hearing
    def _run(self, model, audio, lang):
        segments, info = model.transcribe(audio, language=lang, beam_size=1, vad_filter=True,
                                          condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text.strip() for s in segments).strip(), info

    def transcribe(self, audio: np.ndarray) -> dict:
        """audio: 16 kHz mono float32. Returns {"text", "lang", "confidence", "seconds"}.
        One pass: Whisper detects the language while it writes the text down. Only when it picks a language Nan
        doesn't speak (Tamil for Telugu, say) does it write it down again in the closest of Nan's languages."""
        t = time.time()
        self.last_used = t
        model = self._load()
        if len(audio) < RATE * 0.3:
            return {"text": "", "lang": None, "confidence": 0.0, "seconds": 0.0}
        fixed = self.languages[0] if len(self.languages) == 1 else None
        text, info = self._run(model, audio, fixed)
        lang = fixed or getattr(info, "language", None)
        probs = dict(getattr(info, "all_language_probs", None) or [])
        conf = float(probs.get(lang, getattr(info, "language_probability", 0.0) or 0.0))
        if self.languages and lang not in self.languages:
            best = max(self.languages, key=lambda l: probs.get(l, 0.0))
            if text and probs.get(best, 0.0) > 0.05:
                text, _ = self._run(model, audio, best)
            lang, conf = best, float(probs.get(best, 0.0))
        took = time.time() - t
        log.info("Heard (%s, %.0f%%, %.1fs): %s", lang, conf * 100, took, text[:80])
        return {"text": text, "lang": lang, "confidence": round(conf, 2), "seconds": round(took, 2)}
