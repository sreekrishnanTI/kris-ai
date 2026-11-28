# KRIS AI — Phase 8 Step 2: UI Upgrade (Colour with Meaning) and Home-Screen App — Implementation Report

**Date:** 2026-11-28  
**Phase:** Phase 8 Step 2  
**Status:** Complete (built in Claude Code; design approved from a mockup)

---

## 1. Summary

The first live `/digest` showed real news, but as monospace text with long, unclickable URLs, section numbers that clashed with item numbers, and a UTC timestamp. The web page is now redesigned around the user's brief: **ash black and white, soft gradient light, gentle live motion, and colour used only where it carries meaning.**

| Colour | Meaning | Used for |
| :--- | :--- | :--- |
| Red | Act now | Overdue reminders/to-dos, market fall, unmatched citation `[?]`, low confidence, errors |
| Amber | Look again | Due within 60 minutes, arXiv preprints, medium confidence, `Note:` warnings, stale digest (> 6 h) |
| Green | Safe to rely on | Market rise, high confidence, done |
| Blue | Neutral information | Tech and AI sections |
| Brown | Slow, long-term | Education |
| White / grey | Quiet | Text, links, layout, market news |

## 2. Files

| File | Change |
| :--- | :--- |
| `app/web/page.html` | Rewritten styles and renderer: ash-black theme, gradient-edged cards, drifting background light, rise-in messages, online pulse; safe rich text (headings, lists, citation chips, `Note:` banners, confidence badge and bar, Sources list, clickable links); digest cards; urgency-coloured Today panel, Headlines card, colour legend; manifest and icons linked; all existing features (attachments, voice, notifications, phone logout) kept |
| `app/web/login.html` | Same theme for the phone login page |
| `app/web/icons.py` | New: web app manifest, SVG icon, PNG icons drawn with the standard library (cached) |
| `app/web/server.py` | `urgency()` (overdue / soon / later); `/api/today` adds `urgency`, `headlines`, `digest_time`; `/digest` chat replies add structured `digest` data; `/manifest.webmanifest`, `/icon.svg`, `/icon-192.png`, `/icon-512.png`; CSP `manifest-src 'self'` |
| `app/digest/models.py` | `DigestReport.to_dict()`, `local_time_label()` (local time instead of UTC), sections named instead of numbered |
| `tests/test_web_ui.py` | 16 new tests |
| `README.md` | Section 5i |

No new dependencies. CRLF files were not touched.

## 3. Safety

- Rendering is DOM-only: text goes through `textContent`; `innerHTML` is used only to clear lists (a test enforces this). No `insertAdjacentHTML` or `document.write`.
- Only `http:`/`https:` addresses become links (checked with `URL`), always `target="_blank"` with `rel="noopener noreferrer"`. A `javascript:` link in a reply stays plain text (checked in the browser).
- App files (manifest, icons) contain nothing private and are served without the page token, but still only to the right host (and, for phone access, only to home-network clients). CSP stays `default-src 'none'` with only `manifest-src 'self'` added.
- No service worker: the page embeds a per-run token and must never be cached; the phone entrance also uses a self-signed certificate, where browsers refuse service workers anyway.

## 4. Tests

`tests/test_web_ui.py`: urgency levels; `to_dict` is plain JSON data with section titles; local-time label; sections not numbered while items keep numbers; PNG validity and size; manifest fields; app files served without token and refused for a wrong host; CSP; Today urgency and headlines (and none when the digest is off); `/digest` returns card data, `/digest 2` does not; page safety rules.

**Full suite (Windows venv):** 837 tests, OK (1 skipped: live Gemini).

**Browser check:** a separate test instance (mock model, temporary data folder, real RSS feeds) on desktop (1366×860) and phone (375×812) sizes: digest with 4 sections and 16 items, 32 clickable `https` links, no other link schemes; a sample research answer with chips, `Note:` banner, confidence bar and Sources; a `javascript:` link rendered as text.

## 5. How to Use

Restart KRIS (end `pythonw.exe`, run `Start Kris.bat`). Type `/digest`. On the phone: open KRIS → browser menu → *Add to Home screen*.

## 6. Known Limits

- Market news items are not classified as good or bad news, so they stay grey; only index moves are coloured.
- With a self-signed certificate, phones may add KRIS as a shortcut instead of a full app.
- Normal chat answers (not `/research`) are rendered with the same rich renderer, but small models rarely use headings.

## 7. Stop Button (added after the first live check)

While Kris works, **Send turns into Stop** (red square, also the Esc key). Enter never stops, so typing the next message is safe.

- `POST /api/stop` (token required) sets a stop flag that the running turn checks: before every model request (a wrapper around the provider for that turn), on every streamed word (the Ollama provider now closes the stream when the callback raises a `stops_stream` signal), and before every research step (plan, each search, each page, each note, answer, check).
- A stopped chat turn is rolled back like any failed turn, so nothing from it is kept in the conversation; a stopped `/research` run is saved with status `stopped`, and its question is put back in the input box to fix and resend.
- A model request already in progress finishes first (a few seconds now that thinking is off); a streamed reply stops at once.
- Files: `app/web/server.py` (`stop()`, `_StopCheckProvider`, `_TurnStop`, `/api/stop`), `app/providers/ollama_provider.py`, `app/research/orchestrator.py` (`ResearchStopped`), `app/web/page.html`; tests in `tests/test_web_stop.py` (9). Full suite: 852 tests OK, 1 skipped.

## 8. Next Step

Optional: Tailscale for away-from-home access, Claude summaries, or Phase 7 Steps 5–7 — pending explicit approval.
