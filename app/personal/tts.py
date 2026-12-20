"""Natural offline text-to-speech with the local Kokoro model (kokoro-onnx).

Text is turned into speech on this PC and returned to the page as a WAV; nothing is
stored and nothing leaves the machine.
"""

from __future__ import annotations

import io
import os
import re
import threading
import wave
from pathlib import Path
from typing import Any, Optional

# Voice choices shown in the web app: key -> (label, Kokoro voice, accent)
VOICES = {
    "female": ("Female (US)", "af_heart", "en-us"),
    "male": ("Male (US)", "am_michael", "en-us"),
    "female_uk": ("Female (British)", "bf_emma", "en-gb"),
    "male_uk": ("Male (British)", "bm_george", "en-gb"),
}
MAX_SPEAK_CHARS = 400  # the page sends one sentence or two at a time


class TTSError(ValueError):
    pass


def clean_for_speech(text: str) -> str:
    """Drop markdown symbols that would otherwise be read out or garble the voice."""
    text = re.sub(r"https?://\S+", "a link", str(text or ""))
    text = re.sub(r"[*_#`>|]+", " ", text)
    text = re.sub(r"(?m)^\s*[-•]\s+", "", text)
    return " ".join(text.split())


def to_wav(samples: Any, rate: int) -> bytes:
    import numpy as np

    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()


class VoiceSynth:
    """Loads Kokoro on first use; one sentence is synthesised at a time."""

    def __init__(self, model_path: Path, voices_path: Path, malayalam: Optional[Any] = None) -> None:
        self.model_path = Path(model_path)
        self.voices_path = Path(voices_path)
        self.malayalam: Optional[Any] = malayalam
        self._engine: Any = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, data_dir: Path) -> Optional["VoiceSynth"]:
        """The synthesiser if the model and package are installed, otherwise None (browser voices are used)."""
        folder = Path(os.getenv("KRIS_TTS_MODEL_DIR", str(data_dir / "models" / "kokoro")))
        model, voices = folder / "kokoro-v1.0.fp16.onnx", folder / "voices-v1.0.bin"
        if not (model.is_file() and voices.is_file()):
            return None
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            return None
        from app.personal.malayalam_tts import MalayalamVoice

        return cls(model, voices, malayalam=MalayalamVoice.from_env(data_dir))

    def speak(self, text: str, voice: str = "female") -> bytes:
        from app.personal.malayalam_tts import has_malayalam

        if has_malayalam(text):
            if self.malayalam is not None:
                return self.malayalam.speak(text)
            raise TTSError("No Malayalam voice installed")
        if voice not in VOICES:
            raise TTSError("Unknown voice.")
        clean = clean_for_speech(text)[:MAX_SPEAK_CHARS]
        if not clean:
            raise TTSError("Nothing to say.")
        _, kokoro_voice, accent = VOICES[voice]
        with self._lock:
            if self._engine is None:
                from kokoro_onnx import Kokoro

                self._engine = Kokoro(str(self.model_path), str(self.voices_path))
            samples, rate = self._engine.create(clean, voice=kokoro_voice, speed=1.0, lang=accent)
        return to_wav(samples, rate)
