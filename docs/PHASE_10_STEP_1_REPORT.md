# KRIS AI — Phase 10 Step 1: Portable KRIS (Windows & Linux) + Tailscale Remote Access — Implementation Report

**Date:** 2026-12-10  
**Phase:** Phase 10 Step 1  
**Status:** Complete

---

## 1. Summary

Made KRIS AI portable across Windows and headless Linux servers (such as Oracle Cloud Always Free ARM64 Ubuntu 24.04 or a home Linux server) using the exact same codebase and a single configurable data directory (`KRIS_DATA_DIR`), plus secure-by-default remote web access through `tailscale serve`.

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/personal/pc.py` | Moved `ctypes`/`wintypes` imports and `ctypes.Structure` classes lazily inside Windows-only functions (`_require_windows`), used `getattr(os, "startfile", None)` safely so importing on Linux never fails |
| `app/personal/notifier.py` | On non-Windows platforms, logs desktop popup fallback and relies on web/terminal notifications without importing `ctypes` |
| `app/personal/tools.py` | Safe `getattr(os, "startfile", None)` lookup with clear non-Windows message in `OpenFileOrFolderTool` |
| `app/personal/documents.py` | Replaced hardcoded backslash in `short_path()` with `pathlib.Path` |
| `app/core/config.py` | Added `resolve_data_dir()` and `Settings.data_dir` (`KRIS_DATA_DIR`, defaulting to `<project>/data`) |
| `app/core/logging.py` | `setup_logging()` resolves `kris.log` under `KRIS_DATA_DIR / "logs"` when configured (keeping test temp log isolation intact) |
| `app/digest/store.py` | Default `DigestStore()` DB path resolves via `resolve_data_dir() / "kris_digest.db"` |
| `app/cloud/log.py`, `app/cloud/service.py` | `default_cloud_log_path(data_dir)` places `cloud_sends.jsonl` under `KRIS_DATA_DIR / "logs"` |
| `app/main.py` | Resolves `data_dir` via `KRIS_DATA_DIR` (keeping `MEMORY_DB_PATH` override for `kris_memory.db` only) and attaches `agent.data_dir` |
| `app/interfaces/cli.py` | `/backup` and `/cloud` respect `agent.data_dir` / `resolve_data_dir()` |
| `app/web/__main__.py` | Added `should_open_browser()` checking `--no-browser`, `KRIS_HEADLESS=true`, and Linux without `DISPLAY`/`WAYLAND_DISPLAY`; resolves `data_dir` from `agent.data_dir` |
| `app/web/phone.py` | `default_auth_path()` uses `resolve_data_dir() / "phone.json"`; `_cli()` loads `.env` via `get_settings()` so `KRIS_DATA_DIR` is honored |
| `app/web/server.py` | Added `KRIS_ALLOWED_HOSTS` support (`parse_allowed_hosts`, `_remote_basic_ok`, `_remote_guard`) reusing `PhoneAuth` (`/login`, `Secure+HttpOnly+SameSite=Strict` cookie, lockouts), strict `https://` origin check, 403 refusal with clear setup hint if no password exists, and unchanged loopback behaviour |
| `.env.example` | Documented `KRIS_DATA_DIR`, `KRIS_ALLOWED_HOSTS` (with Tailscale Serve instructions), and `KRIS_HEADLESS` |
| `scripts/linux/install.sh` | Non-sudo installer checking Python >= 3.11, creating `venv`, installing requirements, copying `.env.example` if `.env` absent (LF) |
| `scripts/linux/kris.service` | `systemd` unit template (`User=ubuntu`, `KRIS_HEADLESS=true`, `--no-browser`, `Restart=on-failure`) with install comments (LF) |
| `scripts/linux/start.sh`, `stop.sh`, `set_password.sh` | Linux operational helper scripts (LF) |
| `docs/MOVING_KRIS.md` | Step-by-step migration guide (Windows ↔ Linux ARM / Oracle Cloud / home server, Ollama ARM install, systemd, Tailscale Serve) |
| `tests/test_portable.py` | 12 offline tests covering Linux imports/notifier/headless, `KRIS_DATA_DIR` + `MEMORY_DB_PATH`, Tailscale host/origin/login/lockout/no-password rules, and LF scripts |
| `CLAUDE.md` | Updated status with Phase 10 Step 1 |

No new dependencies. CRLF line endings preserved in `app/main.py`, `app/interfaces/cli.py`, and `.env.example`. Linux scripts strictly use LF (`\n`). `.env` and `Start Kris.bat` were not modified.

---

## 3. Verification

- Verified `tests/test_portable.py`, `tests/test_pc.py`, `tests/test_phone.py`, and `tests/test_web.py`: 49 tests passed.
- Verified full test suite (`venv\Scripts\python -m unittest discover tests`): 884 tests OK (1 skipped: live Gemini).
