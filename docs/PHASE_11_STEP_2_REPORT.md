# KRIS AI — Phase 11 Step 2: Malayalam Voice (Piper TTS + Whisper en,ml + Live Reply Language) — Implementation Report

**Date:** 2026-12-16  
**Phase:** Phase 11 Step 2  
**Status:** Complete

---

## 1. Summary

Added offline Malayalam voice support end-to-end using already-installed libraries (`onnxruntime`, `phonemizer`, `espeakng_loader`, `faster-whisper`, `numpy`, and stdlib): local Piper ONNX synthesis for Malayalam text (`U+0D00–U+0D7F`), Kokoro routing for English sentences, bilingual `"en,ml"` Whisper language detection, per-turn Live reply language steering, and `"malayalam_voice"` capability reporting.

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/personal/malayalam_tts.py` | Added `has_malayalam(text)` and `MalayalamVoice` (lazy-loaded `EspeakBackend("ml")` + `onnxruntime.InferenceSession`, thread lock, `KRIS_ML_TTS_MODEL_DIR` / `KRIS_ML_TTS_VOICE` support, reuses `clean_for_speech`, `to_wav`, `MAX_SPEAK_CHARS`, `TTSError`; never downloads; logs one `WARNING` and raises `TTSError` on runtime error) |
| `app/personal/tts.py` | Updated `VoiceSynth` to attach `MalayalamVoice.from_env(data_dir)` when available and route Malayalam text to it (raising `TTSError("No Malayalam voice installed")` instead of Kokoro gibberish when absent) |
| `app/personal/speech.py` | Added `KRIS_VOICE_LANGUAGE=en,ml` support (runs Whisper auto-detect; if neither `en` nor `ml`, picks the higher-probability candidate and re-runs) and `transcribe_with_language()` returning `(text, language)` |
| `app/web/__main__.py` | Wired `MalayalamVoice.from_env(data_dir)` into `KrisWebApp` alongside `VoiceSynth` |
| `app/web/server.py` | Updated `/api/voice` to return `{"ok", "text", "language"}`, `speak()` to route Malayalam safely without Kokoro fallback, `/api/today` and `/api/live/config` to report `"malayalam_voice": true/false`, and `/api/live/turn/stream` to accept validated optional `language` |
| `app/live/service.py` | Added `resolve_live_reply_language` (accepts client `language` only when `"en"` or `"ml"`, otherwise uses script detection; typed turns use script detection), added `"The user just spoke <English|Malayalam>; reply in that language."` system line, and overrode only profile `language="both"` inside Live while preserving `level` and `length` |
| `app/web/page.html` | Passed `/api/voice` `language` into Live turns, allowed `liveSpeak()` on Malayalam sentences when `malayalam_voice` is enabled, and kept English and Malayalam sentences separate in `speechChunks()` for mixed read-aloud |
| `.env.example` | Documented `KRIS_VOICE_LANGUAGE=en,ml`, `KRIS_ML_TTS_MODEL_DIR`, and `KRIS_ML_TTS_VOICE` (CRLF preserved) |
| `tests/test_malayalam_voice.py` | Added 5 offline tests (script detection, missing files/packages, fake ONNX/phonemizer synthesis, runtime error `WARNING` + no Kokoro fallback, Whisper `en,ml` re-run, `/api/voice` / `/api/speak` / `/api/today` / `/api/live/config`, Live voice/unexpected/typed turn language, and profile `"both"` override without leaking) |
| `tests/test_voice.py`, `tests/test_live.py` | Updated exact assertions for `"language"` on `/api/voice` and the Live turn-language system line |
| `CLAUDE.md` | Updated status with Phase 11 Step 2 |

No new pip packages were installed. `.env` was not edited, and no Git commits were made.

---

## 3. Verification

- Ran `venv\Scripts\python -m unittest tests\test_malayalam_voice.py tests\test_voice.py tests\test_tts.py tests\test_live.py -v`: 28 tests passed (`OK`, including real Whisper and Kokoro checks).
- Ran `venv\Scripts\python -m unittest discover tests`: 936 tests OK (1 skipped: live Gemini).

---

## Review (Claude, 2026-12-16)

- Diff reviewed: voice module never downloads, refuses odd voice names, Malayalam never falls back to Kokoro;
  client "language" accepted only as en/ml; Live overrides only the profile language ("both"), level/length kept.
- Full suite: **936 tests OK, 1 skipped**.
- Live check in the running app (after restart):
  - `/api/live/config` → `malayalam_voice: true`; `/api/speak` English → Kokoro 24 kHz, Malayalam → meera 22.05 kHz.
  - Live typed Malayalam → Malayalam reply (22.7 s, first turn after restart loads the chat model);
    typed English → English reply (6.0 s).
  - `en,ml` recogniser on meera samples + an English Kokoro sentence → `ml`, `ml`, `en` (correct).
- Known limits: whisper-small writes Malayalam speech in Latin letters ("Namaskaram…"), so typed history shows
  Manglish; the reply language is still right. A larger Whisper model (large-v3-turbo) would give Malayalam
  script and better accuracy — a separate step. Old chat messages saved before the diagram fix still show raw JSON.
- The Malayalam voice files live in `data/models/piper/` (ignored by Git; sha256 verified at download).
- **Live listening fix (Claude, page.html):** the voice detector used one loudness level for "start" and "keep
  going" and ended a turn after 0.9 s of quiet, so soft syllables and thinking pauses cut sentences ("can you get
  me") and soft speech was silently dropped. Now: start/keep levels (hysteresis), 1.4 s end pause
  (`LIVE_END_SILENCE_MS`), short sounds give a "say it again" hint, and barge-in needs a louder voice for 0.4 s.
  User confirmed with a real microphone: "now working good".
