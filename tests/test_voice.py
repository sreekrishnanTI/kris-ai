"""v0.7 voice: WAV validation, transcript tidying, the /api/voice endpoint and (if installed) real Whisper."""

from __future__ import annotations

import io
import math
import struct
import unittest
import wave
from pathlib import Path

from app.personal.speech import MAX_AUDIO_BYTES, SpeechError, SpeechRecognizer, decode_wav, tidy_transcript
from tests.test_web import TOKEN, WebTestBase

MODEL_DIR = Path(__file__).resolve().parent.parent / "data" / "models" / "whisper-small"


def wav_bytes(seconds=1.0, rate=16000, channels=1, width=2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        frames = int(seconds * rate)
        tone = (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(frames))
        sample = "<h" if width == 2 else "<b"
        w.writeframes(b"".join(struct.pack(sample, s if width == 2 else s // 256) * channels for s in tone))
    return out.getvalue()


class FakeSpeech:
    def __init__(self, text="remind me to call mom at 6 pm"):
        self.text = text
        self.calls = 0

    def transcribe(self, data):
        self.calls += 1
        decode_wav(data)
        return self.text


class TestAudioValidation(unittest.TestCase):
    def test_accepts_16k_mono_wav(self):
        samples = decode_wav(wav_bytes(1.0))
        self.assertEqual(samples.shape, (16000,))
        self.assertLessEqual(float(abs(samples).max()), 1.0)

    def test_rejects_bad_audio(self):
        cases = {
            "stereo": wav_bytes(channels=2),
            "8 kHz": wav_bytes(rate=8000),
            "8-bit": wav_bytes(width=1),
            "too short": wav_bytes(0.1),
            "not a wav": b"RIFF....not really",
            "too long": b"0" * (MAX_AUDIO_BYTES + 1),
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(SpeechError):
                decode_wav(data)

    def test_tidy_transcript(self):
        self.assertEqual(tidy_transcript(" Remind me at 6 p.m. tomorrow. "), "Remind me at 6 pm tomorrow.")
        self.assertEqual(tidy_transcript("Wake me at 7 a.m."), "Wake me at 7 am")

    def test_not_installed_means_no_recognizer(self):
        self.assertIsNone(SpeechRecognizer.from_env(Path("Z:/nowhere")))


class TestVoiceEndpoint(WebTestBase):
    def post_audio(self, data, token=TOKEN, content_type="application/octet-stream"):
        import http.client
        import json

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}", "Content-Type": content_type, "X-Kris-Token": token}
        conn.request("POST", "/api/voice", body=data, headers=headers)
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        return resp.status, body

    def test_voice_off_when_not_installed(self):
        self.assertFalse(self.request("GET", "/api/today")[1]["voice"])
        status, body = self.post_audio(wav_bytes())
        self.assertEqual(status, 200)
        self.assertIn("not installed", body["error"])

    def test_transcribes_with_recognizer(self):
        self.app.speech = FakeSpeech()
        self.assertTrue(self.request("GET", "/api/today")[1]["voice"])
        status, body = self.post_audio(wav_bytes())
        self.assertEqual((status, body), (200, {"ok": True, "text": "remind me to call mom at 6 pm", "language": "en"}))
        self.assertFalse(self.post_audio(wav_bytes(channels=2))[1]["ok"])
        self.assertEqual(self.post_audio(wav_bytes(), content_type="application/json")[0], 415)
        self.app.speech.text = ""
        self.assertIn("didn't catch", self.post_audio(wav_bytes())[1]["error"])


@unittest.skipUnless((MODEL_DIR / "model.bin").is_file(), "Whisper model not downloaded")
class TestRealWhisper(unittest.TestCase):
    def test_silence_gives_no_text(self):
        silence = io.BytesIO()
        with wave.open(silence, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000)
        self.assertEqual(SpeechRecognizer(MODEL_DIR).transcribe(silence.getvalue()), "")


if __name__ == "__main__":
    unittest.main()
