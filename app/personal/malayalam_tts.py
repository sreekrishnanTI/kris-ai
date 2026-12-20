"""Offline Malayalam text-to-speech via local Piper ONNX model (ml_IN-meera-medium).

Loads phonemizer (espeak-ng ML backend) and ONNX Runtime strictly on demand with zero network downloads.
Reuses clean_for_speech, to_wav, MAX_SPEAK_CHARS, and TTSError from app.personal.tts.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

from app.core.logging import get_logger
from app.personal.tts import MAX_SPEAK_CHARS, TTSError, clean_for_speech, to_wav

logger = get_logger("personal.malayalam_tts")

DEFAULT_ML_VOICE = "ml_IN-meera-medium"
_ML_SCRIPT_RE = re.compile(r"[\u0D00-\u0D7F]")


def has_malayalam(text: str) -> bool:
    """Return True if text contains any Malayalam Unicode block character (U+0D00-U+0D7F)."""
    return bool(_ML_SCRIPT_RE.search(str(text or "")))


class MalayalamVoice:
    """Lazy-loading thread-safe Piper ONNX synthesizer for Malayalam text."""

    def __init__(self, model_path: Path, config_path: Path) -> None:
        self.model_path = Path(model_path)
        self.config_path = Path(config_path)
        self._session: Any = None
        self._backend: Any = None
        self._config: Optional[dict[str, Any]] = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, data_dir: Path) -> Optional["MalayalamVoice"]:
        """Return a MalayalamVoice if model files and required packages exist locally, else None."""
        folder = Path(os.getenv("KRIS_ML_TTS_MODEL_DIR", str(Path(data_dir) / "models" / "piper")))
        voice_name = (os.getenv("KRIS_ML_TTS_VOICE") or DEFAULT_ML_VOICE).strip()
        if not voice_name or "/" in voice_name or "\\" in voice_name or ".." in voice_name:
            return None
        model_path = folder / f"{voice_name}.onnx"
        config_path = folder / f"{voice_name}.onnx.json"
        if not (model_path.is_file() and config_path.is_file()):
            return None
        try:
            import espeakng_loader  # noqa: F401
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
            import phonemizer  # noqa: F401
        except ImportError:
            return None
        return cls(model_path, config_path)

    def _ensure_loaded(self) -> None:
        if self._session is not None and self._backend is not None and self._config is not None:
            return
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            espeak_voice = str((config.get("espeak") or {}).get("voice") or "ml")

            import espeakng_loader
            import onnxruntime as ort
            from phonemizer.backend import EspeakBackend
            from phonemizer.backend.espeak.wrapper import EspeakWrapper

            EspeakWrapper.set_library(espeakng_loader.get_library_path())
            EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
            self._backend = EspeakBackend(espeak_voice, preserve_punctuation=True, with_stress=True)
            self._session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
            self._config = config
        except Exception as exc:
            logger.warning("Malayalam voice initialization failed: %s", type(exc).__name__)
            raise TTSError("Malayalam voice failed to initialize.") from None

    def _phonemes_to_ids(self, phonemes: str, id_map: dict[str, list[int]]) -> list[int]:
        pad_ids = id_map.get("_") or [0]
        ids: list[int] = list(id_map.get("^") or [])
        for ch in phonemes:
            mapped = id_map.get(ch)
            if mapped:
                ids.extend(mapped)
                ids.extend(pad_ids)
        ids.extend(id_map.get("$") or [])
        return ids

    def speak(self, text: str) -> bytes:
        """Synthesize cleaned text into a 16-bit mono WAV byte string."""
        clean = clean_for_speech(text)[:MAX_SPEAK_CHARS]
        if not clean:
            raise TTSError("Nothing to say.")

        with self._lock:
            self._ensure_loaded()
            assert self._config is not None
            try:
                import numpy as np

                phonemes = self._backend.phonemize([clean])[0].strip()
                id_map = self._config.get("phoneme_id_map") or {}
                ids = self._phonemes_to_ids(phonemes, id_map)
                if not ids:
                    raise TTSError("Malayalam voice produced no phonemes.")

                inference = self._config.get("inference") or {}
                noise_scale = float(inference.get("noise_scale", 0.5))
                length_scale = float(inference.get("length_scale", 1.0))
                noise_w = float(inference.get("noise_w", 0.333))
                sample_rate = int((self._config.get("audio") or {}).get("sample_rate", 22050))

                inputs = {
                    "input": np.array([ids], dtype=np.int64),
                    "input_lengths": np.array([len(ids)], dtype=np.int64),
                    "scales": np.array([noise_scale, length_scale, noise_w], dtype=np.float32),
                }
                output = self._session.run(None, inputs)[0]
                samples = np.asarray(output, dtype=np.float32).squeeze()
            except TTSError:
                raise
            except Exception as exc:
                logger.warning("Malayalam TTS synthesis failed: %s", type(exc).__name__)
                raise TTSError("Malayalam voice synthesis failed.") from None
        return to_wav(samples, sample_rate)
