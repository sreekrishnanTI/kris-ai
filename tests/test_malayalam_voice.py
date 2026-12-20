"""Phase 11 Step 2: Malayalam voice (Piper ONNX TTS, Whisper en,ml, Live reply language)."""

from __future__ import annotations

import builtins
import http.client
import io
import json
import os
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import patch

import numpy as np

from app.core.agent import Agent
from app.core.config import Settings
from app.live.service import LiveService
from app.live.store import LiveStore
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.personal.malayalam_tts import MalayalamVoice, has_malayalam
from app.personal.speech import SpeechRecognizer
from app.personal.store import PersonalStore
from app.personal.tts import TTSError, VoiceSynth
from app.profile import save_profile
from app.providers.base import AIProvider, Message, ProviderResponse
from app.tools.registry import ToolRegistry
from app.web.server import KrisWebApp, create_server


def _wav_bytes(seconds: float = 0.5, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate))
    return out.getvalue()


class _FakeProvider(AIProvider):
    def __init__(self, reply: str = "ശരി") -> None:
        super().__init__(model="fake-local", settings=Settings(max_short_term_messages=40))
        self.reply = reply
        self.calls: list[list[Message]] = []

    def generate_response(self, messages: list[Message], tools: Any = None) -> ProviderResponse:
        self.calls.append(list(messages))
        return ProviderResponse(model=self.model, content=self.reply)


class _FakeKokoroVoiceSynth(VoiceSynth):
    def __init__(self, malayalam: Any = None) -> None:
        super().__init__(Path("kokoro.onnx"), Path("voices.bin"), malayalam=malayalam)
        self.kokoro_calls: list[tuple[str, str]] = []
        self._engine = self  # bypass kokoro_onnx import

    def create(self, text: str, voice: str = "af_heart", speed: float = 1.0, lang: str = "en-us"):
        self.kokoro_calls.append((text, voice))
        return np.zeros(2400, dtype=np.float32), 24000


class TestMalayalamVoiceAndRouting(unittest.TestCase):
    def test_script_detection(self) -> None:
        self.assertTrue(has_malayalam("നമസ്കാരം"))
        self.assertTrue(has_malayalam("Hello നമസ്കാരം world"))
        self.assertFalse(has_malayalam("Hello world! 123"))
        self.assertFalse(has_malayalam("தமிழ் हिन्दी"))

    def test_from_env_missing_files_or_packages_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            # Missing files
            self.assertIsNone(MalayalamVoice.from_env(data_dir))

            # Create dummy files, then block onnxruntime import
            piper = data_dir / "models" / "piper"
            piper.mkdir(parents=True)
            (piper / "ml_IN-meera-medium.onnx").write_bytes(b"fake")
            (piper / "ml_IN-meera-medium.onnx.json").write_text("{}", encoding="utf-8")

            orig_import = builtins.__import__

            def fail_ort(name: str, *args: Any, **kwargs: Any) -> Any:
                if name == "onnxruntime":
                    raise ImportError("no onnxruntime")
                return orig_import(name, *args, **kwargs)

            with patch("builtins.__import__", side_effect=fail_ort):
                self.assertIsNone(MalayalamVoice.from_env(data_dir))

            # Env override + package present
            custom_dir = data_dir / "custom_piper"
            custom_dir.mkdir()
            (custom_dir / "custom_ml.onnx").write_bytes(b"fake")
            (custom_dir / "custom_ml.onnx.json").write_text("{}", encoding="utf-8")
            with patch.dict(
                os.environ,
                {"KRIS_ML_TTS_MODEL_DIR": str(custom_dir), "KRIS_ML_TTS_VOICE": "custom_ml"},
                clear=False,
            ), patch.dict(
                sys.modules,
                {
                    "espeakng_loader": types.ModuleType("espeakng_loader"),
                    "onnxruntime": types.ModuleType("onnxruntime"),
                    "phonemizer": types.ModuleType("phonemizer"),
                },
            ):
                mv = MalayalamVoice.from_env(data_dir)
                self.assertIsNotNone(mv)
                self.assertEqual(mv.model_path, custom_dir / "custom_ml.onnx")

    def test_synthesize_with_fake_onnx_and_phonemizer_and_runtime_error_no_kokoro_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            piper = Path(tmp)
            model = piper / "ml.onnx"
            cfg = piper / "ml.onnx.json"
            model.write_bytes(b"onnx")
            cfg.write_text(
                json.dumps(
                    {
                        "audio": {"sample_rate": 22050},
                        "espeak": {"voice": "ml"},
                        "inference": {"noise_scale": 0.5, "length_scale": 1.0, "noise_w": 0.333},
                        "phoneme_id_map": {"^": [1], "$": [2], "_": [0], "n": [10], "a": [11]},
                    }
                ),
                encoding="utf-8",
            )

            recorded_runs: list[dict[str, Any]] = []

            class FakeSession:
                def __init__(self, path: str, providers: Any = None) -> None:
                    self.path = path

                def run(self, out_names: Any, feed: dict[str, Any]) -> list[Any]:
                    recorded_runs.append(feed)
                    return [np.full((1, 1, 11025), 0.1, dtype=np.float32)]

            class FakeEspeakWrapper:
                lib: Optional[str] = None
                data: Optional[str] = None

                @classmethod
                def set_library(cls, p: str) -> None:
                    cls.lib = p

                @classmethod
                def set_data_path(cls, p: str) -> None:
                    cls.data = p

            class FakeEspeakBackend:
                def __init__(self, voice: str, preserve_punctuation: bool = True, with_stress: bool = True) -> None:
                    self.voice = voice

                def phonemize(self, texts: list[str]) -> list[str]:
                    return ["na"]

            fake_ort = types.ModuleType("onnxruntime")
            fake_ort.InferenceSession = FakeSession  # type: ignore[attr-defined]
            fake_loader = types.ModuleType("espeakng_loader")
            fake_loader.get_library_path = lambda: "/fake/libespeak.dll"  # type: ignore[attr-defined]
            fake_loader.get_data_path = lambda: "/fake/espeak-data"  # type: ignore[attr-defined]

            fake_phon = types.ModuleType("phonemizer")
            fake_phon_backend = types.ModuleType("phonemizer.backend")
            fake_phon_backend.EspeakBackend = FakeEspeakBackend  # type: ignore[attr-defined]
            fake_phon_espeak = types.ModuleType("phonemizer.backend.espeak")
            fake_phon_wrapper = types.ModuleType("phonemizer.backend.espeak.wrapper")
            fake_phon_wrapper.EspeakWrapper = FakeEspeakWrapper  # type: ignore[attr-defined]

            modules = {
                "onnxruntime": fake_ort,
                "espeakng_loader": fake_loader,
                "phonemizer": fake_phon,
                "phonemizer.backend": fake_phon_backend,
                "phonemizer.backend.espeak": fake_phon_espeak,
                "phonemizer.backend.espeak.wrapper": fake_phon_wrapper,
            }
            with patch.dict(sys.modules, modules):
                ml_voice = MalayalamVoice(model, cfg)
                synth = _FakeKokoroVoiceSynth(malayalam=ml_voice)

                # Malayalam routes to Piper ONNX
                wav_ml = synth.speak("നമസ്കാരം", "female")
                self.assertTrue(wav_ml.startswith(b"RIFF"))
                with wave.open(io.BytesIO(wav_ml)) as w:
                    self.assertEqual(w.getframerate(), 22050)
                self.assertEqual(len(recorded_runs), 1)
                self.assertEqual(recorded_runs[0]["input"].tolist(), [[1, 10, 0, 11, 0, 2]])
                self.assertEqual(synth.kokoro_calls, [])

                # English still routes to Kokoro
                wav_en = synth.speak("Hello friend", "male")
                self.assertTrue(wav_en.startswith(b"RIFF"))
                self.assertEqual(synth.kokoro_calls, [("Hello friend", "am_michael")])

                # Malayalam with NO Malayalam voice installed -> clear TTSError, never Kokoro
                kokoro_only = _FakeKokoroVoiceSynth(malayalam=None)
                with self.assertRaises(TTSError) as ctx_none:
                    kokoro_only.speak("നമസ്കാരം", "female")
                self.assertIn("No Malayalam voice installed", str(ctx_none.exception))
                self.assertEqual(kokoro_only.kokoro_calls, [])

                # Runtime failure in Malayalam ONNX -> WARNING + TTSError, never Kokoro
                def broken_run(*args: Any, **kwargs: Any) -> Any:
                    raise RuntimeError("onnx crash")

                ml_voice._session.run = broken_run
                with self.assertLogs("kris.personal.malayalam_tts", level="WARNING") as logs:
                    with self.assertRaises(TTSError):
                        synth.speak("നമസ്കാരം", "female")
                self.assertEqual(len(logs.output), 1)
                self.assertEqual(synth.kokoro_calls, [("Hello friend", "am_michael")])


class TestWhisperEnMlAndWebEndpoints(unittest.TestCase):
    def test_en_ml_detection_and_rerun_when_other_language_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            (mdir / "model.bin").write_bytes(b"whisper")

            fake_fw = types.ModuleType("faster_whisper")
            calls: list[Optional[str]] = []

            class FakeWhisperModel:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    pass

                def transcribe(self, samples: Any, beam_size: int = 1, vad_filter: bool = True, language: Optional[str] = None):
                    calls.append(language)
                    if language is None:
                        # Whisper misdetected Tamil, while ml prob > en prob
                        info = SimpleNamespace(
                            language="ta",
                            all_language_probs=[("ta", 0.55), ("ml", 0.35), ("en", 0.10)],
                        )
                        return [SimpleNamespace(text="ignored")], info
                    info = SimpleNamespace(language=language, all_language_probs=[])
                    return [SimpleNamespace(text="സുഖമാണോ")], info

            fake_fw.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
            with patch.dict(sys.modules, {"faster_whisper": fake_fw}), patch.dict(
                os.environ, {"KRIS_VOICE_MODEL_DIR": str(mdir), "KRIS_VOICE_LANGUAGE": "en,ml"}, clear=False
            ):
                rec = SpeechRecognizer.from_env(mdir)
                self.assertIsNotNone(rec)
                self.assertEqual(rec.allowed_languages, ("en", "ml"))
                text, lang = rec.transcribe_with_language(_wav_bytes())
                self.assertEqual(text, "സുഖമാണോ")
                self.assertEqual(lang, "ml")
                self.assertEqual(calls, [None, "ml"])

                # When Whisper directly detects en, no second run occurs
                calls.clear()

                def detect_en(self_inner: Any, samples: Any, beam_size: int = 1, vad_filter: bool = True, language: Optional[str] = None):
                    calls.append(language)
                    return [SimpleNamespace(text="Hello Kris")], SimpleNamespace(language="en", all_language_probs=[])

                FakeWhisperModel.transcribe = detect_en  # type: ignore[method-assign]
                text2, lang2 = rec.transcribe_with_language(_wav_bytes())
                self.assertEqual((text2, lang2), ("Hello Kris", "en"))
                self.assertEqual(calls, [None])

    def test_web_voice_speak_today_and_live_config_and_turn_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pstore = PersonalStore(":memory:")
            save_profile(pstore, {"language": "both", "level": "beginner", "length": "short"})
            persistent = SQLitePersistentMemory(":memory:")
            provider = _FakeProvider("ശരി!")
            agent = Agent(
                provider=provider,
                memory=ShortTermMemory(),
                tool_registry=ToolRegistry(),
                settings=Settings(max_short_term_messages=40),
                persistent_memory=persistent,
                personal_store=pstore,
            )
            live_store = LiveStore(":memory:")
            agent.live = LiveService(live_store, provider, personal_store=pstore)

            class FakeSpeech:
                def transcribe_with_language(self, wav_bytes: bytes) -> tuple[str, str]:
                    return "നമസ്കാരം", "ml"

            class FakeMLVoice:
                def __init__(self) -> None:
                    self.calls: list[str] = []

                def speak(self, text: str) -> bytes:
                    self.calls.append(text)
                    return _wav_bytes(0.3, rate=22050)

            ml_voice = FakeMLVoice()
            tts = _FakeKokoroVoiceSynth(malayalam=ml_voice)
            web_app = KrisWebApp(agent, pstore, token="ml-tok", speech=FakeSpeech(), tts=tts, malayalam_tts=ml_voice)
            server = create_server(web_app, 0)
            port = server.server_address[1]
            import threading

            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def req(method: str, path: str, body: Any = None, ctype: str = "application/json") -> tuple[int, bytes]:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    headers = {"Host": f"127.0.0.1:{port}", "X-Kris-Token": "ml-tok", "Content-Type": ctype}
                    payload = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
                    conn.request(method, path, body=payload, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    conn.close()
                    return resp.status, raw

                # 1. /api/today & /api/live/config report malayalam_voice: true
                st, raw = req("GET", "/api/today")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(raw)["malayalam_voice"])

                st, raw = req("GET", "/api/live/config")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(raw)["malayalam_voice"])

                # 2. /api/voice returns {"ok", "text", "language"}
                st, raw = req("POST", "/api/voice", _wav_bytes(), ctype="application/octet-stream")
                self.assertEqual(st, 200)
                vdata = json.loads(raw)
                self.assertEqual(vdata, {"ok": True, "text": "നമസ്കാരം", "language": "ml"})

                # 3. Mixed sentences route separately in /api/speak
                st_ml, _ = req("POST", "/api/speak", {"text": "നമസ്കാരം", "voice": "female"})
                st_en, _ = req("POST", "/api/speak", {"text": "Hello!", "voice": "female"})
                self.assertEqual((st_ml, st_en), (200, 200))
                self.assertEqual(ml_voice.calls, ["നമസ്കാരം"])
                self.assertEqual(tts.kokoro_calls, [("Hello!", "af_heart")])

                # 4. Live voice turn with language="ml", unexpected client value ignored, and typed turn script detection
                sid = json.loads(req("POST", "/api/live/start", {"brain": "local"})[1])["session_id"]

                # Voice ml turn
                st, _ = req("POST", "/api/live/turn/stream", {"session_id": sid, "text": "Hello transliterated", "source": "voice", "language": "ml"})
                self.assertEqual(st, 200)
                sys_ml = provider.calls[-1][0].content
                self.assertIn("The user just spoke Malayalam; reply in that language.", sys_ml)
                # Profile "both" must NOT leak into Live, while level & length DO remain
                self.assertNotIn("keeping English technical terms", sys_ml)
                self.assertIn("beginner", sys_ml)
                self.assertIn("short", sys_ml)

                # Unexpected language value ignored -> script detection ("English" for Latin text, "Malayalam" for Malayalam script)
                req("POST", "/api/live/turn/stream", {"session_id": sid, "text": "Plain English question", "source": "voice", "language": "klingon"})
                self.assertIn("The user just spoke English; reply in that language.", provider.calls[-1][0].content)

                req("POST", "/api/live/turn/stream", {"session_id": sid, "text": "ഇന്ന് എന്താണ് വിശേഷം", "source": "text"})
                self.assertIn("The user just spoke Malayalam; reply in that language.", provider.calls[-1][0].content)

                # Live config & today report malayalam_voice: false when removed; /api/speak gives 400 for Malayalam text
                web_app.malayalam_tts = None
                tts.malayalam = None
                self.assertFalse(json.loads(req("GET", "/api/live/config")[1])["malayalam_voice"])
                self.assertFalse(json.loads(req("GET", "/api/today")[1])["malayalam_voice"])
                st_no_ml, raw_no_ml = req("POST", "/api/speak", {"text": "നമസ്കാരം", "voice": "female"})
                self.assertEqual(st_no_ml, 400)
                self.assertIn("No Malayalam voice installed", json.loads(raw_no_ml)["error"])
            finally:
                server.shutdown()
                server.server_close()
                agent.close()
                live_store.close()


if __name__ == "__main__":
    unittest.main()
