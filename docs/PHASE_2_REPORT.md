# KRIS AI — Phase 2 Implementation & Security Audit Report

**Project**: KRIS AI (Personal Artificial Intelligence Assistant)  
**Milestone**: Phase 2 — Real AI Provider & Structured Tool Calling  
**Status**: COMPLETE  
**Date**: October 2026  
**Target Architecture**: Python 3.11 Standard Library + Minimal Dependencies  

---

## 1. Executive Summary

Phase 2 successfully transitions KRIS AI from an offline-only mock system to a functional assistant connected to **ONE real LLM provider (Google Gemini)** while preserving the modular `AIProvider` abstraction and maintaining a zero-compromise security posture.

All Phase 1 functionality, design patterns, and test suites were preserved without breaking changes. 163 tests now pass (162 automated offline tests + 1 skipped live integration test) with zero failures.

---

## 2. Files Summary

### Files Created
| File | Role / Purpose |
|---|---|
| [`app/providers/gemini_provider.py`](file:///d:/Kris%20AI/app/providers/gemini_provider.py) | Concrete `AIProvider` connecting to Google Gemini REST API (`urllib.request`). Features header-based API key authentication, secret redaction, message role mapping, tool declaration conversion, and error handling. |
| [`tests/test_gemini.py`](file:///d:/Kris%20AI/tests/test_gemini.py) | Unit and security tests for `GeminiProvider` using mock HTTP responses. Tests text responses, single/multiple tool calls, HTTP 400/401/429/500 errors, timeout handling, secret masking, and optional live integration test. |
| [`tests/test_phase2_tools_security.py`](file:///d:/Kris%20AI/tests/test_phase2_tools_security.py) | Unit and security tests covering schema-driven argument validation, unexpected argument rejection, wrong type detection, oversized argument payload rejection, duplicate tool requests, privilege escalation attempts, prompt injection resistance, and infinite loop limits. |
| [`docs/PHASE_2_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_2_REPORT.md) | Comprehensive engineering and security report for Phase 2. |

### Files Modified
| File | Modification Details |
|---|---|
| [`app/providers/base.py`](file:///d:/Kris%20AI/app/providers/base.py) | Added optional `tools: Optional[list[dict[str, Any]]] = None` parameter to `AIProvider.generate_response()`. Added type validation to `ToolCallRequest` verifying `arguments` is a dictionary. |
| [`app/providers/mock_provider.py`](file:///d:/Kris%20AI/app/providers/mock_provider.py) | Updated `MockProvider.generate_response()` to accept `tools=None` parameter. |
| [`app/providers/__init__.py`](file:///d:/Kris%20AI/app/providers/__init__.py) | Exported `GeminiProvider`. |
| [`app/tools/base.py`](file:///d:/Kris%20AI/app/tools/base.py) | Enhanced `BaseTool.validate_input()` to perform schema-driven validation: required argument checks, unexpected argument rejection when `additionalProperties: False`, strict type checking (`string`, `integer`, `boolean`, `number`, `array`, `object`), numeric range constraints, string maxLength, and oversized argument DoS guards. |
| [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py) | Updated `Agent.process()` to pass available tool schemas from `ToolRegistry.list_tools()` to the provider. Added backward compatibility fallback for single-argument mock providers. Added duplicate tool request rejection tracking (`round_seen_ids`). |
| [`app/core/config.py`](file:///d:/Kris%20AI/app/core/config.py) | Updated `load_settings()` to accept `GEMINI_API_KEY` as an alternative environment variable for `AI_API_KEY`. |
| [`app/main.py`](file:///d:/Kris%20AI/app/main.py) | Updated `create_agent()` bootstrap to instantiate `GeminiProvider` when `settings.ai_provider == "gemini"`. |
| [`.env.example`](file:///d:/Kris%20AI/.env.example) | Added explicit configuration documentation for Gemini provider and API keys. |
| [`README.md`](file:///d:/Kris%20AI/README.md) | Updated architecture diagram, capabilities, limitations, and quick start guide for Phase 2. |

---

## 3. Architecture & Provider Flow

### High-Level Architecture

```text
User Input
    │
    ▼
Agent Input Validation (Length & Type Checks)
    │
    ▼
ShortTermMemory (FIFO Conversation Context)
    │
    ▼
AIProvider [MockProvider | GeminiProvider]
    │
    ├── (Model generates text) ───────────────► Final Assistant Response
    │
    └── (Model requests tool invocation)
            │
            ▼
      ToolCallRequest (name, arguments)
            │
            ▼
      Agent Orchestrator
            │
            ▼
      ToolRegistry
            │
            ├── 1. Existence Check (Is tool registered?)
            ├── 2. Autonomy Policy Check (tool.level <= policy.max_level)
            ├── 3. Prohibited Level Check (LEVEL_4 is permanently blocked)
            └── 4. Schema-Driven Argument Validation (BaseTool.validate_input)
                        │
                        ▼
                  Tool Execution (_run)
                        │
                        ▼
                  ToolResult (Success / Failure DATA)
                        │
                        ▼
                  Agent records ToolResult in ShortTermMemory (as MessageRole.TOOL)
                        │
                        ▼
                  AIProvider (Sends tool response back to LLM)
                        │
                        ▼
                  Final Assistant Response ──► CLI Presentation
```

### The Gemini Provider Implementation

The `GeminiProvider` connects to the Google Gemini v1beta REST API using Python's standard library `urllib.request`.

1. **Zero New Third-Party Dependencies**: No `google-generativeai`, `langchain`, or `openai` packages were installed. Pure Python 3.11 standard library only.
2. **Authentication via Header**: The API key is passed strictly through the `x-goog-api-key` HTTP header. It is **never placed in the URL query string**, eliminating the risk of exposure in server logs, proxy access logs, or browser histories.
3. **Turn Sequencing & Role Mapping**:
   - `MessageRole.USER` ➔ `role: "user"`
   - `MessageRole.ASSISTANT` ➔ `role: "model"`
   - `MessageRole.TOOL` ➔ `role: "function"` with structured `functionResponse` payload
   - `MessageRole.SYSTEM` ➔ top-level `systemInstruction` field
   - Adjacent messages of identical roles are automatically merged into single content turns with multiple parts, ensuring compliance with Gemini API turn ordering rules.
4. **Tool Schema Translation**:
   - Tool definitions from `ToolRegistry.list_tools()` are converted into Gemini `functionDeclarations`.
   - Types are normalized to uppercase OpenAPI types (`OBJECT`, `STRING`, `INTEGER`, etc.).
   - Proprietary/non-OpenAPI attributes such as `additionalProperties` are stripped for Gemini compatibility while remaining enforced on the host side.

---

## 4. Structured Tool-Calling Flow & Boundaries

1. **No Code Execution**: The model is never permitted to submit arbitrary Python code or shell commands. Tool calls are strictly restricted to:
   - Tool identifier (`name: str`)
   - Structured JSON parameters (`arguments: dict[str, Any]`)
2. **Host-Side Authority**: The model cannot invoke Python functions directly. Invocations must pass through `Agent` ➔ `ToolRegistry` ➔ `BaseTool.validate_input()` ➔ `BaseTool._run()`.
3. **Tool Output as Pure Data**: The output of tool execution is encapsulated inside an immutable `ToolResult`, converted to JSON text, and stored in conversation memory under `MessageRole.TOOL`. It is never parsed by `eval()` or executed as instructions.
4. **Duplicate Request Defense**: If the LLM generates multiple tool requests with identical call IDs in the same round, the orchestrator detects the collision and safely returns a failure `ToolResult` for duplicates without executing them twice.

---

## 5. Schema-Driven Argument Validation

Validation is implemented at the core of `BaseTool.validate_input()`:

| Check | Action Taken | Error Type |
|---|---|---|
| **Arguments Container** | Must be a Python `dict`. | `ToolValidationError("Tool arguments must be a dictionary...")` |
| **Payload Size Guard** | Strings longer than 10,000 characters are rejected. | `ToolValidationError("Argument '...' exceeds maximum allowed string length...")` |
| **Unexpected Arguments** | If `additionalProperties: False`, unrecognized keys are rejected. | `ToolValidationError("Unexpected argument(s)...")` |
| **Missing Arguments** | All fields declared in schema `required` must be present. | `ToolValidationError("Missing required argument: '...'")` |
| **Type Integrity** | Strictly asserts types: `string`, `integer`, `boolean`, `number`, `array`, `object`. Specifically prevents Python `bool` being accepted as `int`. | `ToolValidationError("Argument '...' must be of type integer...")` |
| **Numeric & String Constraints** | Validates `minimum`, `maximum`, and `maxLength`. | `ToolValidationError("Argument '...' exceeds maximum length...")` |

---

## 6. Security Audit & Defenses

| Threat Vector | Mitigation Strategy | Verification |
|---|---|---|
| **API Key Leakage** | API keys are marked `repr=False` in `Settings`, scrubbed from `GeminiProvider.__repr__`, transmitted only in HTTP headers, and stripped from error messages before raising exceptions. | Verified in `test_safe_repr_redacts_api_key`, `test_http_400_mapped_to_invalid_request_error`, `test_secrets_are_not_printed_by_cli`. |
| **Privilege Escalation** | AI passing `autonomy_level` or `max_allowed_level` in arguments has zero effect. Tool autonomy is determined solely by the registered tool object. | Verified in `test_privilege_escalation_attempt_in_arguments_blocked` and `test_ai_cannot_change_tool_autonomy_level`. |
| **Arbitrary Code Execution (ACE)** | Zero usage of `eval()`, `exec()`, or dynamic module loading. Tool arguments are strictly typed JSON. | Verified across codebase and with monkeypatched `os.system` / `subprocess` traps in tests. |
| **Shell & OS Command Injection** | No shell execution APIs exist in the application. Standard tools perform only read-only datetime and static metadata lookups. | Verified in `test_zero_os_shell_execution` and `test_no_shell_subprocess_execution_occurs`. |
| **Prompt Injection** | Prompt injection strings attempting to override tool policy or request prohibited tools are blocked by `ToolRegistry` enforcement. Policy is host-governed. | Verified in `test_privilege_escalation_attempt_in_arguments_blocked`. |
| **Tool Output Injection** | Malicious injection payloads returned by external tools are recorded strictly as raw JSON data in memory. | Verified in `test_tool_output_injection_remains_data`. |
| **Traceback & Path Leakage** | Tool exceptions caught inside `BaseTool.execute()` are masked as generic `ToolResult.fail("Tool execution failed: <ExceptionType>")`. Internal paths are never returned. | Verified in `test_traceback_and_sensitive_file_leakage_prevented`. |
| **Infinite Tool Loops** | The tool execution loop enforces `max_tool_rounds` (default: 5 rounds). If the model requests continuous tool rounds without answering, the agent aborts. | Verified in `test_infinite_tool_loop_limit_enforced`. |
| **Prohibited Tool Execution** | Tools registered with `AutonomyLevel.LEVEL_4` cannot be executed under any circumstances, even if policy levels are modified. | Verified in `test_level_4_execution_permanently_denied`. |

---

## 7. Environment Variables Reference

| Variable | Type | Default | Description |
|---|---|---|---|
| `APP_NAME` | string | `KRIS AI` | Application branding identifier. |
| `APP_ENV` | string | `development` | Operating environment (`development`, `testing`, `production`). |
| `LOG_LEVEL` | string | `INFO` | Console logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
| `AI_PROVIDER` | string | `mock` | Active model provider: `mock` (offline) or `gemini` (live Google Gemini). |
| `AI_MODEL` | string | `mock-v1` | Model name. For Gemini: `gemini-1.5-flash` or `gemini-1.5-pro`. |
| `AI_API_KEY` | string | `None` | Primary API credential for cloud providers. Masked in representation. |
| `GEMINI_API_KEY` | string | `None` | Alternative environment variable for Gemini API key. |
| `MAX_SHORT_TERM_MESSAGES`| integer | `20` | Maximum messages preserved in short-term conversation memory (1–100). |
| `MAX_INPUT_LENGTH` | integer | `2000` | Maximum character length accepted from user terminal input (10–10000). |
| `RUN_LIVE_GEMINI_TESTS` | string | `None` | Set to `"1"` with a valid API key to enable live API integration test. |

---

## 8. Test Suite Verification

### Execution Command
```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Results
- **Previous Test Count (Phase 1)**: 125 tests
- **New Test Count (Phase 2)**: 163 tests (+38 tests added)
- **Passed**: 162
- **Failed**: 0
- **Errors**: 0
- **Skipped**: 1 (Live Gemini integration test, skipped by default when `RUN_LIVE_GEMINI_TESTS != "1"`)
- **Execution Time**: ~0.055 seconds

All 125 Phase 1 tests continue to pass with zero modifications or regressions.

---

## 9. Current Limitations (Phase 2)

While Phase 2 establishes a real LLM provider and secure structured tool calling, the following boundaries remain strictly in place:
1. **Single Real Provider**: Only Google Gemini is connected. OpenAI, Anthropic, and local Ollama are deferred to later phases.
2. **Ephemeral Memory Only**: Memory remains in-process short-term memory. Conversation resets when the CLI process terminates.
3. **No Voice or Audio**: No speech-to-text or text-to-speech pipelines.
4. **No Vision or Screen Capture**: No camera, image parsing, or screen capture capabilities.
5. **No System Control**: No shell commands, no mouse/keyboard emulation, no arbitrary filesystem writes.
6. **No Background Execution**: Operations are strictly interactive and synchronous per user input turn.

---

## 10. Known Risks & Technical Debt

1. **Gemini Rate Limits (Free Tier)**: Google AI Studio free tier enforces requests-per-minute (RPM) and requests-per-day (RPD) caps. `GeminiProvider` detects HTTP 429 and maps it to `ProviderUnavailableError("Gemini API rate limit exceeded.")`, but client-side exponential backoff retry logic is not yet implemented.
2. **Token Truncation vs Turn Truncation**: Conversation memory currently trims based on message count (FIFO queue), not token counting. In long conversations with large tool outputs, context window limits could theoretically be approached before turn limits trigger.

---

## 11. Recommendations for Phase 3

1. **Persistent Memory Subsystem**: Implement local SQLite storage for long-term user preferences, profile facts, and conversation history indexing.
2. **Level 1 Safe Action Tools**: Introduce low-risk host tools (e.g. read-only local file reading within a restricted sandbox directory, or safe local network checks) with strict path traversal protections.
3. **Multi-Provider Switcher**: Add configuration-driven provider switching (`openai`, `anthropic`, `ollama`) using the established `AIProvider` contract.
4. **Exponential Backoff & Retries**: Add jittered backoff retry handling for cloud provider rate limits.
