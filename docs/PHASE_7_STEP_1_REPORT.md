# KRIS AI — Phase 7 Step 1: Safe Web Fetcher & Page Reader — Implementation Report

**Date:** 2026-11-24  
**Phase:** Phase 7 Step 1 (Research Mode)  
**Status:** Complete (off by default; enable with `KRIS_RESEARCH_ENABLED=true`)  
**Plan:** `docs/PHASE_7_RESEARCH_MODE_PLAN.md`

---

## 1. Summary

KRIS can now read one public web page, plain-text file or online PDF when the user gives a link, through a new read-only tool, `read_web_page`. The feature is disabled unless `KRIS_RESEARCH_ENABLED=true` is set. The tool-isolation rule planned for Step 4/7 was brought forward: after web content enters a turn, only read-only tools can run for the rest of that turn.

## 2. Files

| File | Change |
| :--- | :--- |
| `app/research/__init__.py` | New package exports |
| `app/research/fetcher.py` | `SafeFetcher`, URL checks, SSRF guard, redirect / size / time / type limits |
| `app/research/extract.py` | HTML → text (stdlib `html.parser`), PDF → text (`pypdf`), part splitting |
| `app/research/tools.py` | `ReadWebPageTool` (LEVEL_0), `research_enabled()`, `create_research_tools()` |
| `app/core/agent.py` | Read-only lock after untrusted content; system rule for `<web_page_text>` |
| `app/main.py` | Registers the tool and allows it in the scope only when enabled |
| `.env.example`, `README.md` | `KRIS_RESEARCH_ENABLED` documented (README section 5g) |
| `tests/test_research_fetcher.py` | 28 new tests |

No new dependencies.

## 3. Security Design

### 3.1 SSRF guard (`fetcher.py`)
- Only `https://` (plain `http://` only with `allow_http=True`, not used by the tool), ports 80/443, no `user:password@` URLs; `file:`, `ftp:`, `javascript:` and other schemes are refused before any network access.
- The check runs **inside `connect()`** of custom `HTTPConnection`/`HTTPSConnection` classes: the host is resolved, and if **any** answer is not a public address (loopback, private, CGNAT `100.64/10`, link-local incl. `169.254.169.254`, multicast, reserved, unspecified, IPv4-mapped IPv6) the request is refused. The socket then connects to the vetted address while TLS still verifies the real host name. Because this happens per connection, every redirect and any DNS answer that changes between lookups is covered.
- Redirects are limited to 3 and re-checked with the same URL rules.
- System proxy variables are ignored, so a proxy cannot be used to reach local addresses.

### 3.2 Resource limits
- 15 s timeout, 2 MB download cap (HTML/text is cut and marked; PDFs over the cap are refused), content-type allow-list (HTML, plain text, JSON, XML, PDF), `Accept-Encoding: identity`.
- Responses and `HTTPError` objects are always closed.

### 3.3 Prompt-injection defence
- Page text is wrapped in `<web_page_text>…</web_page_text>` and labelled as untrusted; the system instruction tells the model never to follow instructions inside it.
- **Read-only lock (`Agent.process`)**: tools may declare `returns_untrusted_content = True`. Once such a tool succeeds in a turn, later rounds of that turn are offered only `LEVEL_0` tools, and any non-read-only call is refused with a safety message even if the model requests it. A page that says "add a note", "set a reminder" or "open an app" therefore cannot cause the action. A failed page read does not trigger the lock.

## 4. Tests

`tests/test_research_fetcher.py` (28 tests, network mocked except a throwaway local server):
- URL rules, public/private address classification, mixed DNS answers, localhost refused before any connection.
- Real opener path against a local server: redirect followed and UTF-8 (Malayalam) decoded, redirect to `192.168.1.1` blocked, redirect loop stopped.
- Content-type refusal, size cap, large PDF refusal, `HTTPError` closed, timeouts/network errors mapped, proxies ignored.
- Extraction: scripts, menus, header/footer removed; headings and lists kept; Malayalam kept; part splitting.
- Tool: LEVEL_0 + untrusted flag, wrapping, parts, error messages, schema, off by default.
- Agent lock: `add_note` blocked and not offered after a page read; works normally without web content; failed read does not lock.

Full suite in a copy of the project: **694 tests**. The only failures (59) are identical before and after this change and come from the test environment (GitPython not installed, Windows-only path tests); run `python -m unittest discover tests` on the host to confirm.

## 5. How to Use

1. Add `KRIS_RESEARCH_ENABLED=true` to `.env`.
2. Restart KRIS.
3. Ask, e.g., *"Summarise https://en.wikipedia.org/wiki/Kochi_Metro"*.

## 6. Next Step

**Phase 7 Step 2 — Search Sources** (Wikipedia, arXiv, Semantic Scholar/OpenAlex, PubMed, optional web search), pending explicit approval.
