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


class SpeechRecognizer:
    """Loads the Whisper model on first use and transcribes one recording at a time."""

    def __init__(self, model_dir: Path, language: Optional[str] = "en") -> None:
        self.model_dir = Path(model_dir)
        self.language = language  # None = detect (about 2 s slower on CPU)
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
        language = os.getenv("KRIS_VOICE_LANGUAGE", "en").strip().lower()
        return cls(model_dir, None if language in {"", "auto"} else language)

    def transcribe(self, wav_bytes: bytes) -> str:
        samples = decode_wav(wav_bytes)
        with self._lock:
            if self._model is None:
                os.environ.setdefault("HF_HUB_OFFLINE", "1")  # never reach out to the internet
                from faster_whisper import WhisperModel

                self._model = WhisperModel(str(self.model_dir), device="cpu", compute_type="int8",
                                           cpu_threads=os.cpu_count() or 4)
            segments, _ = self._model.transcribe(samples, beam_size=1, vad_filter=True, language=self.language)
            text = " ".join(segment.text.strip() for segment in segments)
        return tidy_transcript(text)
