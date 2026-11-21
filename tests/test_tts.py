"""Natural voices: text cleaning, the /api/speak endpoint and (if installed) real Kokoro speech."""

from __future__ import annotations

import http.client
import io
import json
import unittest
import wave
from pathlib import Path

from app.personal.tts import VOICES, TTSError, VoiceSynth, clean_for_speech, to_wav
from tests.test_web import TOKEN, WebTestBase

MODEL_DIR = Path(__file__).resolve().parent.parent / "data" / "models" / "kokoro"


class FakeTTS:
    def __init__(self):
        self.calls = []

    def speak(self, text, voice="female"):
        if voice not in VOICES:
            raise TTSError("Unknown voice.")
        self.calls.append((text, voice))
        import numpy as np
        return to_wav(np.zeros(2400, dtype="float32"), 24000)


class TestCleaning(unittest.TestCase):
    def test_markdown_and_links_are_not_read_out(self):
        self.assertEqual(clean_for_speech("**Due:** Rs. 640\n- pay at https://bank.example/x"),
                         "Due: Rs. 640 pay at a link")

    def test_not_installed_means_none(self):
        self.assertIsNone(VoiceSynth.from_env(Path("Z:/nowhere")))


class TestSpeakEndpoint(WebTestBase):
    def speak(self, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/speak", body=json.dumps(body).encode(),
                     headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", "X-Kris-Token": TOKEN})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, resp.getheader("Content-Type"), data

    def test_without_natural_voices(self):
        self.assertEqual(self.request("GET", "/api/today")[1]["voices"], [])
        self.assertEqual(self.speak({"text": "hello", "voice": "female"})[0], 404)

    def test_returns_wav_for_known_voices(self):
        self.app.tts = FakeTTS()
        voices = self.request("GET", "/api/today")[1]["voices"]
        self.assertEqual([v["id"] for v in voices], ["female", "male", "female_uk", "male_uk"])
        status, ctype, data = self.speak({"text": "Hello there.", "voice": "male"})
        self.assertEqual((status, ctype), (200, "audio/wav"))
        self.assertTrue(data.startswith(b"RIFF"))
        self.assertEqual(self.speak({"text": "x", "voice": "robot"})[0], 400)
        self.assertEqual(self.speak({"text": 5})[0], 400)


@unittest.skipUnless((MODEL_DIR / "voices-v1.0.bin").is_file(), "Kokoro model not downloaded")
class TestRealKokoro(unittest.TestCase):
    def test_female_and_male_voices_speak(self):
        synth = VoiceSynth.from_env(MODEL_DIR.parent.parent)
        for voice in ("female", "male"):
            with wave.open(io.BytesIO(synth.speak("Hello, I'm Kris.", voice))) as w:
                self.assertGreater(w.getnframes() / w.getframerate(), 0.5)
        with self.assertRaises(TTSError):
            synth.speak("   ", "female")


if __name__ == "__main__":
    unittest.main()
