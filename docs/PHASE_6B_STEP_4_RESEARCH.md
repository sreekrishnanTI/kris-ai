# KRIS AI — Phase 6B Step 4: Reliability Research & Planning Report

**Date:** 2026-10-27  
**Phase:** Phase 6B Step 4 (Reliability Research & Planning)  
**Status:** Complete (Read-Only Investigation; Awaiting Explicit Approval)  
**Deliverable:** `docs/PHASE_6B_STEP_4_RESEARCH.md`  

---

## 1. Executive Summary

Following the completion of **Phase 6B Step 3** (configurable provider timeouts, bounded HTTP 429 retry recovery, safe provider error formatting, and `.env.example` documentation refinement), this research step conducts an evidence-based investigation of the remaining reliability risks across KRIS AI.

The scope of investigation covers:
- Provider request, response, and socket lifecycle handling.
- Timeout and retry boundary conditions.
- Malformed, empty, or unparseable provider responses.
- Transport drops and network unavailability.
- Rate-limit handling and `Retry-After` header extraction.
- User-facing error diagnostics and secret-scrubbing guarantees.
- Transactional conversation-memory rollback under abnormal conditions.
- Provider configuration validation and default timeout preservation.
- Test coverage of realistic failure and edge paths.

### Primary Conclusion
KRIS AI's foundational error-handling architecture (bounded retries, timeout enforcement, secret scrubbing, and transactional rollback in `Agent.process`) is robust. However, a critical defect exists at the boundary between provider response parsing and agent memory commitment: **when a provider returns an empty text payload without tool calls (e.g., due to model cutoff, candidate safety filtering, or in-payload error structures), the orchestrator treats it as a successful turn (`AgentResponse.success=True`), commits a blank assistant message to short-term memory, writes an empty conversation record to durable SQLite storage, and suppresses transactional rollback**.

This report documents this defect alongside two related provider-layer reliability risks, evaluates their impact, and recommends a narrowly scoped, safe next implementation step.

---

## 2. Current State Evidence

### 2.1 Worktree & Repository Baseline
Inspection of `git status --short` confirms:
- Pre-existing modifications across `app/`, `tests/`, and `docs/` from Phases 4, 5, 6A, and 6B Steps 1–3 are fully intact.
- The polish to `.env.example` (`# AI_TIMEOUT_SECONDS=`) is cleanly uncommitted and preserved.
- Untracked files in `app/development/`, `tests/test_development_*`, `tests/test_logging.py`, and previous phase verification scripts remain preserved.
- No files were deleted, reset, stashed, or modified during this research step.

### 2.2 Invariant Verification Against Architectural Documentation
Cross-referencing the active codebase against `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, and `docs/LEARNING_GUIDE.md` verifies the following invariants:
1. **Deny-by-Default Autonomy**: `ToolRegistry` strictly enforces Level 0 (safe observation) and Level 1 (scoped preferences), while permanently blocking Level 4 and rejecting unauthorized operations.
2. **Human Approval Gate**: Sensitive planning operations require explicit human approval via `ApprovalManager`.
3. **No Automatic Provider Failover**: `ProviderRouter` instantiates exactly one configured provider; no automatic switching or fallback between cloud and local models occurs during execution.
4. **Bounded Retries**: Only transient HTTP 500, 502, 503, 504 and rate-limit HTTP 429 with valid `Retry-After <= 2.0s` are retried (max 2 total attempts). Timeouts and arbitrary network errors are never retried.
5. **Secret Redaction**: API keys, Bearer tokens, and secrets are masked in `Settings.__repr__`, `Settings.to_safe_dict()`, `SecretScrubbingFormatter`, and `scrub_secrets()`.
6. **Transactional Memory Rollback**: `Agent.process` captures a `memory_snapshot` before each turn and restores it in `finally` if `turn_completed` is False.

---

## 3. Investigation of Reliability Areas

| Area | Current Implementation Status | Verified Status |
| :--- | :--- | :--- |
| **Provider Request/Response Handling** | Uses standard library `urllib.request`. Success path uses `with urllib.request.urlopen(...) as resp:`. | **Defect identified:** `HTTPError` instances on retry and error paths do not explicitly close underlying sockets. |
| **Timeout & Retry Boundaries** | Bounded to 2 attempts max. Retries only transient 5xx and 429 with `Retry-After <= 2.0s`. Immediate retry for 0s / past dates. | **Robust.** Fully verified by unit tests. |
| **Malformed / Empty Responses** | Providers parse JSON. However, empty string output with no tool calls is accepted as a valid `ProviderResponse`. | **Defect identified:** Empty model responses are treated as successful turns, polluting memory. |
| **Network & Transport Failures** | `URLError`, `TimeoutError`, and generic `Exception` mapped to `ProviderTimeoutError` or `ProviderUnavailableError`. | **Robust.** Non-retried, correctly classified. |
| **Rate-Limit & `Retry-After`** | Robust parsing in `parse_retry_after()` supporting float seconds and RFC 7231 / RFC 9110 HTTP dates. | **Robust.** Fully verified. |
| **Safe Error Diagnostics** | `scrub_secrets()` applied to `ProviderError` messages in `Agent.process()`, truncated to 300 characters. | **Robust.** No raw prompts or credentials exposed. |
| **Conversation Memory Rollback** | `finally: if not turn_completed: self.memory.restore(memory_snapshot)` in `Agent.process()`. | **Defect identified:** Empty provider responses set `turn_completed = True`, bypassing rollback. |
| **Logging Reliability** | Sensitive data scrubbed via `SecretScrubbingFormatter`. | **Robust.** |
| **Configuration Validation** | `Settings.ai_timeout_seconds` clamped to [5.0, 600.0]s. Provider defaults (Gemini 30s, Ollama 60s) preserved. | **Robust.** |
| **Failure Path Test Coverage** | Comprehensive coverage for HTTP status codes, timeouts, and rate limits. | **Gap identified:** No tests for empty content, candidate safety blocks, or in-payload Ollama errors. |

---

## 4. Prioritized Verified Risks (Top 3)

### Risk 1: Empty or Aborted Provider Responses Bypass Memory Rollback and Pollute Short-Term and Persistent Memory
- **Severity**: High (Integrity & Operational Defect).
- **Practical Impact**:
  When an AI provider returns an empty content string without tool calls, `Agent.process()` treats the turn as successful. It:
  1. Adds `Message(role=ASSISTANT, content="")` to in-memory `ShortTermMemory`.
  2. Persists `User: <input>\nAssistant: ` to SQLite `data/kris_memory.db`.
  3. Sets `turn_completed = True`, completely suppressing the transactional memory rollback.
  4. Returns `AgentResponse(success=True, content="")` to the user without explanation.
  
  **Downstream Consequence:** On the subsequent conversation turn, the empty assistant message is included in `build_context()`. When transmitted to Gemini, the Gemini API rejects empty text parts with `HTTP 400 Bad Request: Invalid content, text cannot be empty`. On Ollama, empty assistant messages violate standard chat templates, destabilizing conversation coherence.
- **Evidence in Code**:
  - `app/core/agent.py:441–467`:
    ```python
    if not provider_response.has_tool_calls:
        assistant_message = Message(
            role=MessageRole.ASSISTANT,
            content=provider_response.content,
        )
        self.memory.add_message(assistant_message)
        ...
        turn_completed = True
        return AgentResponse(success=True, content=provider_response.content, ...)
    ```
  - `app/providers/gemini_provider.py:419–438`: If a candidate is blocked by safety filters during generation, `parts` is empty, `combined_text` is `""`, and `ProviderResponse(content="", finish_reason="safety", tool_calls=[])` is returned.
  - `app/providers/ollama_provider.py:247–285`: If Ollama emits an empty content message, `ProviderResponse(content="", finish_reason="stop", tool_calls=[])` is returned.
- **Classification**: Confirmed defect in orchestrator turn completion and test coverage gap.
- **Likelihood & Consequences**: Moderate-to-high (triggers on model truncation, safety filter engagement, or provider output anomalies). Corrupts conversational state and crashes subsequent requests.
- **Smallest Safe Corrective Change**:
  In `app/core/agent.py` (`Agent.process`):
  Validate `provider_response` before completing the turn. If `not provider_response.has_tool_calls` and not `provider_response.content.strip()`, treat it as a provider failure:
  ```python
  if not provider_response.has_tool_calls:
      if not provider_response.content or not provider_response.content.strip():
          return AgentResponse(
              success=False,
              content="",
              tool_calls=tuple(accumulated_tool_calls),
              tool_results=tuple(accumulated_tool_results),
              error="AI Provider returned an empty response.",
          )
  ```
  Because `turn_completed` remains `False`, the `finally` block executes `self.memory.restore(memory_snapshot)`, cleaning up the user message from memory and preventing any write to persistent storage.
- **Focused Tests Needed**:
  - Unit test in `tests/test_agent.py`: verify that when a provider returns `ProviderResponse(content="", tool_calls=[])`, `Agent.process()` returns `success=False`, `error="AI Provider returned an empty response."`, and restores `agent.memory` to its pre-turn state.
  - Unit test in `tests/test_agent.py`: verify that whitespace-only responses (`"   \n  "`) are similarly rejected and rolled back.
- **Regression & Security Risks**: Zero security risk. Strengthens integrity guarantees. Does not impact normal turns with non-empty content or tool calls.
- **Estimated Effort**: Very low (~8 lines of orchestrator logic, ~25 lines of unit tests).

---

### Risk 2: Provider In-Payload Errors and Candidate Safety Blocks Swallowed as Valid Responses
- **Severity**: Medium-to-High (Error Classification Defect).
- **Practical Impact**:
  - **Ollama In-Payload Errors**: The Ollama HTTP API returns error payloads formatted as `{"error": "model 'xyz' not found"}` or `{"error": "out of memory"}`. In `OllamaProvider._parse_ollama_response()`, the code only checks `isinstance(raw_json, dict)`. It does not check `if "error" in raw_json:`. Because `raw_json.get("message", {})` is empty, `content_text` defaults to `""`, and Ollama provider returns a valid-looking `ProviderResponse(content="", finish_reason="stop")`, silently discarding the server's error message.
  - **Gemini Candidate Safety Blocks**: When the Gemini API blocks generation mid-stream due to content safety policies, `candidates[0]` contains `finishReason: "SAFETY"` (or `"RECITATION"` / `"BLOCKLIST"`), while `content.parts` is omitted. `GeminiProvider._parse_gemini_response()` sets `finish_reason = "safety"`, but does not raise an exception.
- **Evidence in Code**:
  - `app/providers/ollama_provider.py:242–250`:
    ```python
    def _parse_ollama_response(self, raw_json: dict[str, Any]) -> ProviderResponse:
        if not isinstance(raw_json, dict):
            raise ProviderUnavailableError("Ollama returned non-dictionary response.")

        message_obj = raw_json.get("message", {})
        content_text = message_obj.get("content", "") or ""
    ```
  - `app/providers/gemini_provider.py:380–435`: `candidate.get("finishReason")` is recorded, but non-stop finish reasons without text or tool calls do not raise `ProviderUnavailableError`.
- **Classification**: Confirmed defect in response parsing and test coverage gap.
- **Likelihood & Consequences**: Moderate (occurs on model configuration mistakes, local Ollama memory exhaustion, or Gemini content moderation blocks). Causes loss of actionable error diagnostics.
- **Smallest Safe Corrective Change**:
  - In `OllamaProvider._parse_ollama_response()`:
    ```python
    if "error" in raw_json:
        err_msg = str(raw_json["error"]).strip()
        raise ProviderUnavailableError(f"Ollama server reported an error: {err_msg}")
    ```
  - In `GeminiProvider._parse_gemini_response()`:
    ```python
    finish_reason_raw = candidate.get("finishReason", "STOP")
    if finish_reason_raw.upper() in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"}:
        raise ProviderUnavailableError(f"Gemini response blocked by content policy: {finish_reason_raw}")
    ```
- **Focused Tests Needed**:
  - In `tests/test_ollama.py`: `test_in_payload_error_raises_provider_unavailable_error`.
  - In `tests/test_gemini.py`: `test_candidate_safety_finish_reason_raises_provider_unavailable_error`.
- **Regression & Security Risks**: Low. Conforms to existing `ProviderUnavailableError` hierarchy; callers in `Agent.process()` already catch and sanitize `ProviderError`.
- **Estimated Effort**: Very low (~12 lines across two provider files, ~30 lines of tests).

---

### Risk 3: Open HTTP Sockets Held During Retries and Network Error Handling (`HTTPError` Socket Leak)
- **Severity**: Low-to-Medium (Resource Hygiene Defect).
- **Practical Impact**:
  In standard library `urllib.request`, an `urllib.error.HTTPError` is an open stream object holding an active network socket connection. While successful calls are wrapped in `with urllib.request.urlopen(...) as resp:`, `HTTPError` is caught as an exception:
  ```python
  except urllib.error.HTTPError as http_err:
      raw_err = http_err.read().decode("utf-8")
      if http_err.code in RETRYABLE_HTTP_STATUSES and attempt < MAX_REQUEST_ATTEMPTS:
          time.sleep(...)
          continue
  ```
  `http_err.close()` is never invoked. In the retry loop, a subsequent `urlopen()` request is initiated while the socket from the failed attempt remains unclosed, waiting for garbage collection. On Windows systems, this keeps sockets in `CLOSE_WAIT` or `TIME_WAIT` states and emits `ResourceWarning` under test runners or sustained error bursts.
- **Evidence in Code**:
  - `app/providers/ollama_provider.py:155–210`.
  - `app/providers/gemini_provider.py:289–348`.
- **Classification**: Confirmed resource lifecycle defect.
- **Likelihood & Consequences**: Low during manual CLI usage; moderate under repeated transient errors, rate limits, or automated test suites.
- **Smallest Safe Corrective Change**:
  In both providers, wrap `http_err` handling to ensure `http_err.close()` is called before `continue` or inside a `finally` block:
  ```python
  try:
      # handle http_err reading and retry checks
  finally:
      try:
          http_err.close()
      except Exception:
          pass
  ```
- **Focused Tests Needed**:
  - Verify that `http_err.close()` is called during simulated 503 and 429 retry handling in `test_gemini.py` and `test_ollama.py`.
- **Regression & Security Risks**: Zero regression or security risk.
- **Estimated Effort**: Very low (~10 lines of code across both providers).

---

## 5. Recommended Next Step

### Recommendation: Phase 6B Step 5 — Defensive Response Validation & Memory Rollback Integrity

We recommend implementing the **Defensive Response Validation & Memory Rollback Integrity** package as the single next step.

#### Why This Step Must Come Next:
1. **Directly Protects Conversation Integrity**: Memory rollback is a core architectural invariant of KRIS AI. Leaving a path where failed, empty, or safety-blocked model outputs are recorded as successful turns corrupts both short-term context and persistent SQLite storage.
2. **Cohesive and Minimal Scope**: The three prioritized risks (orchestrator empty-turn rejection, provider safety/error parsing, and socket cleanup) all belong to the exact same response lifecycle. Addressing them together completes the provider reliability hardening envisioned for Phase 6B without architectural drift.
3. **No External Dependencies**: Requires zero new libraries, configuration changes, or API modifications.

#### Why Competing Candidates Can Wait:
- **Additional AI Providers**: Out of scope for Phase 6B; local Ollama, cloud Gemini, and Mock provider meet all current project needs.
- **Streaming Responses**: Adding chunked transfer/streaming would require fundamental changes to the agent orchestration loop and CLI interface, introducing large regression risks before turn integrity is hardened.
- **Exponential Backoff**: Given the conservative retry boundary (maximum 2 attempts, bounded to 2.0s), exponential backoff adds unnecessary complexity over the existing tested linear backoff.

---

## 6. Proposed Implementation Scope & Verification Plan

### Proposed Files to Modify
1. `app/core/agent.py`:
   - Reject empty content strings in `Agent.process` when `has_tool_calls` is False.
   - Return structured `AgentResponse(success=False, error="AI Provider returned an empty response.")` and preserve memory snapshot rollback.
2. `app/providers/gemini_provider.py`:
   - Detect non-stop `finishReason` values (`SAFETY`, `RECITATION`, `BLOCKLIST`) in `_parse_gemini_response` and raise `ProviderUnavailableError`.
   - Call `http_err.close()` in `HTTPError` handling.
3. `app/providers/ollama_provider.py`:
   - Inspect `raw_json` for `"error"` in `_parse_ollama_response` and raise `ProviderUnavailableError`.
   - Call `http_err.close()` in `HTTPError` handling.
4. `tests/test_agent.py`:
   - Add unit tests verifying transactional rollback on empty and whitespace-only provider responses.
5. `tests/test_gemini.py`:
   - Add unit tests verifying `finishReason: "SAFETY"` raises `ProviderUnavailableError`.
   - Add unit test verifying `http_err.close()` is invoked during retries.
6. `tests/test_ollama.py`:
   - Add unit tests verifying in-payload `"error"` raises `ProviderUnavailableError`.
   - Add unit test verifying `http_err.close()` is invoked during retries.

### Security and Regression Considerations
- **Autonomy Levels**: Completely unchanged; no autonomy level modifications.
- **Privacy & Secret Redaction**: Preserved; `ProviderError` messages continue to be scrubbed by `scrub_secrets()`.
- **Backward Compatibility**: Fully preserved; all existing tests in `test_agent.py`, `test_gemini.py`, and `test_ollama.py` continue to pass.

---

## 7. Explicit Implementation Approval Checkpoint

> [!IMPORTANT]
> **Approval Checkpoint**: This document concludes the read-only research and planning phase for **Phase 6B Step 4**.  
> **No application code, tests, or configuration files have been modified.**  
> Development will proceed to implementation (Phase 6B Step 5) only upon explicit user approval of this plan.
