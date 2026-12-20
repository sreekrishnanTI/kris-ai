"""Offline speech-to-text with a local Whisper model (faster-whisper).

Audio arrives from the web page as a short 16 kHz mono 16-bit WAV, is transcribed in
memory and discarded; nothing is written to disk and nothing leaves this PC.
"""

from __future__ import annotations

import io
import os
import re
import threading
import wave
from pathlib import Path
from typing import Any, Optional

SAMPLE_RATE = 16000
MAX_SECONDS = 60
MAX_AUDIO_BYTES = MAX_SECONDS * SAMPLE_RATE * 2 + 1024  # 16-bit mono plus a WAV header


class SpeechError(ValueError):
    pass


def decode_wav(data: bytes) -> Any:
    """Validate a 16 kHz mono 16-bit WAV and return float32 samples in [-1, 1]."""
    import numpy as np

    if len(data) > MAX_AUDIO_BYTES:
        raise SpeechError(f"Recordings can be at most {MAX_SECONDS} seconds.")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise SpeechError("Audio must be 16 kHz mono 16-bit WAV.")
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError):
        raise SpeechError("That is not a valid WAV recording.") from None
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size < SAMPLE_RATE // 4:
        raise SpeechError("The recording is too short.")
    return samples


def tidy_transcript(text: str) -> str:
    """Whisper writes '6 p.m.'; the rest of Kris understands '6 pm'."""
    text = re.sub(r"\b([ap])\.\s?m\.(?=\s|$|[,!?])", r"\1m", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _pick_allowed_language(
    info: Any,
    model: Any,
    samples: Any,
    allowed: tuple[str, ...],
) -> str:
    """Choose the highest-probability language from allowed codes using Whisper info/detect_language."""
    probs_list = getattr(info, "all_language_probs", None)
    if not probs_list and hasattr(model, "detect_language"):
        try:
            _, _, probs_list = model.detect_language(samples)
        except Exception:
            probs_list = None
    prob_map: dict[str, float] = {}
    for entry in probs_list or ():
        if isinstance(entry, (tuple, list)) and len(entry) >= 2:
            prob_map[str(entry[0]).strip().lower()] = float(entry[1])
    best = allowed[0]
    best_prob = -1.0
    for code in allowed:
        score = prob_map.get(code, -1.0)
        if score > best_prob:
            best_prob = score
            best = code
    return best


class SpeechRecognizer:
    """Loads the Whisper model on first use and transcribes one recording at a time."""

    def __init__(
        self,
        model_dir: Path,
        language: Optional[str] = "en",
        allowed_languages: Optional[tuple[str, ...]] = None,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.language = language  # None = detect (about 2 s slower on CPU)
        self.allowed_languages: tuple[str, ...] = tuple(allowed_languages or ())
        self._model: Any = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, data_dir: Path) -> Optional["SpeechRecognizer"]:
        """The recognizer if the model and package are installed, otherwise None (voice input off)."""
        model_dir = Path(os.getenv("KRIS_VOICE_MODEL_DIR", str(data_dir / "models" / "whisper-small")))
        if not (model_dir / "model.bin").is_file():
            return None
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return None
        raw = os.getenv("KRIS_VOICE_LANGUAGE", "en").strip().lower()
        if raw in {"", "auto"}:
            return cls(model_dir, language=None)
        if "," in raw:
            choices = tuple(dict.fromkeys(p.strip() for p in raw.split(",") if p.strip()))
            if len(choices) == 1:
                return cls(model_dir, language=choices[0])
            if choices:
                return cls(model_dir, language=None, allowed_languages=choices)
            return cls(model_dir, language=None)
        return cls(model_dir, language=raw)

    def transcribe_with_language(self, wav_bytes: bytes) -> tuple[str, str]:
        """Transcribe WAV bytes and return (cleaned_text, detected_or_configured_language)."""
        samples = decode_wav(wav_bytes)
        with self._lock:
            if self._model is None:
                os.environ.setdefault("HF_HUB_OFFLINE", "1")  # never reach out to the internet
                from faster_whisper import WhisperModel

                self._model = WhisperModel(str(self.model_dir), device="cpu", compute_type="int8",
                                           cpu_threads=os.cpu_count() or 4)
            segments, info = self._model.transcribe(samples, beam_size=1, vad_filter=True, language=self.language)
            detected = (getattr(info, "language", None) or self.language or "").strip().lower()
            if self.allowed_languages and detected not in self.allowed_languages:
                chosen = _pick_allowed_language(info, self._model, samples, self.allowed_languages)
                segments, _ = self._model.transcribe(samples, beam_size=1, vad_filter=True, language=chosen)
                detected = chosen
            text = " ".join(segment.text.strip() for segment in segments)
        return tidy_transcript(text), detected or (self.language or "en")

    def transcribe(self, wav_bytes: bytes) -> str:
        text, _ = self.transcribe_with_language(wav_bytes)
        return text
