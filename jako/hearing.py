"""Jako's ears: turns what Nan said into text and tells which language it was (English, German, Telugu, Hindi...).

Uses Whisper (faster-whisper, runs on this computer, nothing is sent anywhere, no audio is kept). The browser's own
speech recognition only understands the one language picked in the window, so Jako uses it just to notice
"Hey Jako"; the actual command is transcribed here.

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

    # ------------------------------------------------------------------ the model
    def _load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from faster_whisper import WhisperModel
                    t = time.time()
                    threads = max(1, min(4, (os.cpu_count() or 2) - 1))
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                               cpu_threads=threads, download_root=str(self.dir))
                    log.info("Speech recognition ready (Whisper %s, %.1fs)", self.model_name, time.time() - t)
        return self._model

    def warm_up(self) -> None:
        """Load the model in the background at start, so the first question isn't slow."""
        def run():
            try:
                self._load()
                self.transcribe(np.zeros(RATE // 2, dtype=np.float32))
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                log.warning("Speech recognition not available: %s", self.error)
        threading.Thread(target=run, daemon=True, name="jako-ears").start()

    def available(self) -> bool:
        return not self.error

    # ------------------------------------------------------------------ hearing
    def _pick_language(self, model, audio: np.ndarray) -> tuple[str | None, float]:
        """Which of Nan's languages this is. Whisper scores all languages; only Nan's own count."""
        if len(self.languages) == 1:
            return self.languages[0], 1.0
        try:
            _, _, probs = model.detect_language(audio)
            probs = dict(probs)
        except Exception:                              # older faster-whisper: let transcribe detect it
            return None, 0.0
        best = max(self.languages, key=lambda l: probs.get(l, 0.0))
        return best, float(probs.get(best, 0.0))

    def transcribe(self, audio: np.ndarray) -> dict:
        """audio: 16 kHz mono float32. Returns {"text", "lang", "confidence", "seconds"}."""
        t = time.time()
        model = self._load()
        if len(audio) < RATE * 0.3:
            return {"text": "", "lang": None, "confidence": 0.0, "seconds": 0.0}
        lang, conf = self._pick_language(model, audio)
        segments, info = model.transcribe(audio, language=lang, beam_size=1, vad_filter=True,
                                          condition_on_previous_text=False, without_timestamps=True)
        text = " ".join(s.text.strip() for s in segments).strip()
        lang = lang or getattr(info, "language", None)
        if lang not in self.languages and self.languages:  # detected something Nan doesn't speak: say it in English
            lang = self.languages[0]
        took = time.time() - t
        log.info("Heard (%s, %.0f%%, %.1fs): %s", lang, conf * 100, took, text[:80])
        return {"text": text, "lang": lang, "confidence": round(conf, 2), "seconds": round(took, 2)}
