"""Agent orchestration subsystem for KRIS AI.

Connects User Input -> Input Validation -> Short-Term Memory -> AI Provider ->
Tool Registry -> Memory Update -> Structured Agent Response.

Security Architecture:
    The Agent orchestrates provider, memory, and tools but NEVER grants itself
    permission to execute tools. Tool authorization remains exclusively under
    the host application's ToolRegistry policy (deny-by-default).
    Model output and tool outputs are strictly treated as untrusted data.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core.config import Settings, get_settings
from app.git import GitIsolationManager, GitIsolationContext
from app.memory.base import BasePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, UserTask
from app.providers.base import (
    AIProvider,
    Message,
    MessageRole,
    ProviderError,
    ToolCallRequest,
)
from app.providers.mock_provider import MockProvider
from app.tools.base import ToolResult
from app.tools.registry import ToolRegistry, create_default_registry

# Maximum rounds of tool calling per user turn to prevent infinite agent loops
DEFAULT_MAX_TOOL_ROUNDS: int = 3


@dataclass(frozen=True)
class AgentResponse:
    """Immutable structured response returned by the Agent orchestrator.
    
    Attributes:
        success: Whether the processing turn succeeded.
        content: The assistant's final text response.
        tool_calls: Tuple of all tool calls requested during this turn.
        tool_results: Tuple of all tool results executed during this turn.
        error: Sanitized error description if success is False.
        usage: Optional token/computation usage statistics.
    """
    success: bool
    content: str = ""
    tool_calls: tuple[ToolCallRequest, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    error: Optional[str] = None
    usage: Optional[dict[str, int]] = None

    def to_dict(self) -> dict[str, Any]:
        """Convert agent response to a clean dictionary."""
        return {
            "success": self.success,
            "content": self.content,
            "tool_calls": [
                {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                for tc in self.tool_calls
            ],
            "tool_results": [tr.to_dict() for tr in self.tool_results],
            "error": self.error,
            "usage": self.usage,
        }

    def __repr__(self) -> str:
        status = "SUCCESS" if self.success else f"FAILED({self.error})"
        preview = self.content[:60] + "..." if len(self.content) > 60 else self.content
        return f"AgentResponse(status={status}, tools={len(self.tool_calls)}, content={preview!r})"


class Agent:
    """Core Agent Orchestrator for KRIS AI.
    
    Coordinates the perception-reasoning-action loop while strictly preserving
    the security boundaries between the model, memory, and the tool registry.
    """

    def __init__(
        self,
        provider: Optional[AIProvider] = None,
        memory: Optional[ShortTermMemory] = None,
        tool_registry: Optional[ToolRegistry] = None,
        settings: Optional[Settings] = None,
        max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
        persistent_memory: Optional[BasePersistentMemory] = None,
        scope: Optional[Any] = None,
        approval_manager: Optional[ApprovalManager] = None,
        isolation_manager: Optional[GitIsolationManager] = None,
    ) -> None:
        """Initialize the Agent with dependency injection.
        
        Args:
            provider: The AI model provider contract. Defaults to MockProvider.
            memory: Short-term conversation memory. Defaults to ShortTermMemory.
            tool_registry: Safe tool registry. Defaults to create_default_registry().
            settings: Application configuration. Defaults to get_settings().
            max_tool_rounds: Maximum tool-loop iterations before aborting.
            persistent_memory: Optional persistent database backend (e.g. SQLitePersistentMemory).
            scope: Optional PermissionScope constraining tools, projects, and permissions.
            approval_manager: Optional ApprovalManager coordinating task planning and human authorization.
            isolation_manager: Optional GitIsolationManager coordinating Git branch and worktree isolation.
        """
        self.settings: Settings = settings if settings is not None else get_settings()
        self.provider: AIProvider = (
            provider
            if provider is not None
            else MockProvider(
                model=self.settings.ai_model,
                settings=self.settings,
            )
        )
        self.memory: ShortTermMemory = (
            memory
            if memory is not None
            else ShortTermMemory(settings=self.settings)
        )
        self.persistent_memory: Optional[BasePersistentMemory] = persistent_memory
        self.tool_registry: ToolRegistry = (
            tool_registry
            if tool_registry is not None
            else create_default_registry(
                settings=self.settings,
                persistent_memory=self.persistent_memory,
            )
        )
        self.max_tool_rounds: int = max(1, max_tool_rounds)
        self.scope: Optional[Any] = scope
        self.approval_manager: ApprovalManager = (
            approval_manager
            if approval_manager is not None
            else ApprovalManager(persistent_memory=self.persistent_memory)
        )
        self.isolation_manager: Optional[GitIsolationManager] = isolation_manager

    def create_task(
        self,
        description: str,
        title: str = "",
        metadata: Optional[dict[str, Any]] = None,
    ) -> UserTask:
        """Intake and register a new user development task."""
        return self.approval_manager.create_task(
            description=description,
            title=title,
            metadata=metadata,
        )

    def create_plan_for_task(
        self,
        task_or_description: str | UserTask,
        steps_data: Optional[list] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Plan:
        """Create, validate, and prepare a plan in READY_FOR_APPROVAL status."""
        return self.approval_manager.create_plan_for_task(
            task_or_description=task_or_description,
            steps_data=steps_data,
            metadata=metadata,
        )

    def approve_plan(self, plan_id: str, approver: str = "human_user") -> Plan:
        """Explicitly authorize a plan through the human approval gate."""
        return self.approval_manager.approve(plan_id, approver=approver)

    def reject_plan(self, plan_id: str, reason: str = "", rejecter: str = "human_user") -> Plan:
        """Explicitly reject a plan."""
        return self.approval_manager.reject(plan_id, reason=reason, rejecter=rejecter)

    def get_plan(self, plan_id: str) -> Optional[Plan]:
        """Retrieve a registered plan by ID."""
        return self.approval_manager.get_plan(plan_id)

    def list_plans(self) -> list[Plan]:
        """Return all tracked plans."""
        return self.approval_manager.list_plans()

    def prepare_isolation(self, plan_id: str) -> GitIsolationContext:
        """Prepare Git isolation (branch + disposable worktree) for an approved plan."""
        if not self.isolation_manager:
            raise RuntimeError("Git isolation manager is not configured on this agent.")
        return self.isolation_manager.prepare_isolation(plan_id)

    def get_isolation_context(self, plan_id: str) -> Optional[GitIsolationContext]:
        """Retrieve existing Git isolation context for a plan."""
        if not self.isolation_manager:
            return None
        return self.isolation_manager.get_isolation_context(plan_id)

    def cleanup_isolation(self, plan_id: str, force: bool = False) -> None:
        """Safely clean up disposable worktree for a plan."""
        if self.isolation_manager:
            self.isolation_manager.cleanup_isolation(plan_id, force=force)

    def build_context(self, user_input: str = "") -> list[Message]:
        """Construct provider message context combining durable memory and short-term dialogue.
        
        Architecture:
            SQLite -> Memory retrieval -> Context construction -> Provider
        """
        messages: list[Message] = []

        # 1. Retrieve persistent memory if configured
        if self.persistent_memory is not None:
            memory_snippets: list[str] = []
            try:
                # Retrieve active user preferences
                prefs = self.persistent_memory.find_records(
                    category="user_preference",
                    limit=20,
                )
                if prefs:
                    pref_lines = [
                        f"- {p.key}: {p.content}" for p in prefs if p.key and p.content
                    ]
                    if pref_lines:
                        memory_snippets.append("USER PREFERENCES:\n" + "\n".join(pref_lines))

                # Query-relevant memory recall (keywords >= 3 chars)
                if user_input:
                    tokens = [
                        t.strip()
                        for t in re.findall(r"\b[A-Za-z0-9_-]{3,}\b", user_input)
                    ]
                    seen_record_ids: set[str] = set()
                    relevant_records = []
                    for token in tokens[:4]:
                        records = self.persistent_memory.find_records(
                            query=token, limit=3
                        )
                        for rec in records:
                            if rec.id not in seen_record_ids and rec.category != "user_preference":
                                seen_record_ids.add(rec.id)
                                relevant_records.append(rec)

                    if relevant_records:
                        rec_lines = [
                            f"- [{r.category}] {r.content[:150]}"
                            for r in relevant_records[:5]
                        ]
                        memory_snippets.append("RELEVANT MEMORIES:\n" + "\n".join(rec_lines))
            except Exception:
                # Memory retrieval failure must never crash the turn
                pass

            if memory_snippets:
                context_block = "\n\n".join(memory_snippets)
                system_msg = Message(
                    role=MessageRole.SYSTEM,
                    content=f"[PERSISTENT MEMORY CONTEXT]\n{context_block}\n[END PERSISTENT MEMORY CONTEXT]",
                )
                messages.append(system_msg)

        # 2. Append short-term conversation turns
        messages.extend(self.memory.get_messages())
        return messages

    def _detect_and_store_preference(self, text: str) -> None:
        """Heuristic detection of common user preferences to persist durably."""
        if not self.persistent_memory:
            return
        match = re.search(
            r"\b(?:my\s+preferred\s+name\s+is|call\s+me)\s+([A-Za-z0-9_-]+)",
            text,
            re.IGNORECASE,
        )
        if match:
            name = match.group(1).strip()
            try:
                self.persistent_memory.set_preference("preferred_name", name)
            except Exception:
                pass

    def process(self, user_input: str) -> AgentResponse:
        """Process user input through the secure orchestration pipeline.
        
        Pipeline:
            1. Input Validation
            2. Record User Message in Short-Term Memory
            3. Context Construction (Persistent Memory + Short-Term History)
            4. Query AI Provider
            5. Inspect Response for Tool Requests
            6. If Tool Request -> Execute via ToolRegistry, record result, loop to Provider
            7. Record Assistant Response in Short-Term Memory & Persistent Memory
            8. Return Structured AgentResponse
            
        Args:
            user_input: Raw input string from the user.
            
        Returns:
            AgentResponse: Structured result container.
        """
        # 1. Input Validation (Defensive input sanitation)
        validation_error = self._validate_user_input(user_input)
        if validation_error:
            return AgentResponse(success=False, error=validation_error)

        cleaned_input = user_input.strip()

        # Automatic preference detection for durable information
        if self.persistent_memory is not None:
            self._detect_and_store_preference(cleaned_input)

        # 2. Append User Message to Memory
        user_message = Message(role=MessageRole.USER, content=cleaned_input)
        self.memory.add_message(user_message)

        # 3. Orchestration & Tool Loop
        accumulated_tool_calls: list[ToolCallRequest] = []
        accumulated_tool_results: list[ToolResult] = []
        round_count = 0

        while True:
            # Provide current chronological conversation context + persistent memory to provider
            current_context = self.build_context(cleaned_input)

            try:
                available_tools = self.tool_registry.list_tools()
                try:
                    provider_response = self.provider.generate_response(
                        current_context,
                        tools=available_tools if available_tools else None,
                    )
                except TypeError:
                    # Backward compatibility for providers/mocks accepting only (messages)
                    provider_response = self.provider.generate_response(current_context)
            except ProviderError as prov_err:
                return AgentResponse(
                    success=False,
                    content="",
                    tool_calls=tuple(accumulated_tool_calls),
                    tool_results=tuple(accumulated_tool_results),
                    error=f"AI Provider error: {prov_err}",
                )

            # Check for tool invocation requests
            if not provider_response.has_tool_calls:
                # Normal assistant message: store in memory and complete turn
                assistant_message = Message(
                    role=MessageRole.ASSISTANT,
                    content=provider_response.content,
                )
                self.memory.add_message(assistant_message)

                # Optionally persist conversation turn to persistent memory
                if self.persistent_memory:
                    try:
                        self.persistent_memory.store_record(
                            category="conversation",
                            content=f"User: {cleaned_input}\nAssistant: {provider_response.content}",
                            metadata={"role": "assistant"},
                        )
                    except Exception:
                        pass

                return AgentResponse(
                    success=True,
                    content=provider_response.content,
                    tool_calls=tuple(accumulated_tool_calls),
                    tool_results=tuple(accumulated_tool_results),
                    usage=provider_response.usage,
                )

            # Tool Request Encountered
            round_count += 1
            if round_count > self.max_tool_rounds:
                return AgentResponse(
                    success=False,
                    content="",
                    tool_calls=tuple(accumulated_tool_calls),
                    tool_results=tuple(accumulated_tool_results),
                    error=(
                        f"Exceeded maximum tool execution rounds ({self.max_tool_rounds}). "
                        "Infinite tool loop prevented."
                    ),
                )

            # Execute requested tools through the host ToolRegistry
            round_seen_ids: set[str] = set()
            for tool_call in provider_response.tool_calls:
                accumulated_tool_calls.append(tool_call)

                if tool_call.id in round_seen_ids:
                    tool_result = ToolResult.fail(
                        f"Duplicate tool call request with id '{tool_call.id}' rejected."
                    )
                else:
                    round_seen_ids.add(tool_call.id)
                    # ToolRegistry enforces lookup, existence, scope policy, and input schema
                    tool_result = self.tool_registry.execute(
                        name=tool_call.name,
                        arguments=tool_call.arguments,
                        scope=self.scope,
                    )
                accumulated_tool_results.append(tool_result)

                # Security: Tool output is strictly treated as untrusted data payload
                serialized_tool_data = json.dumps(tool_result.to_dict(), default=str)
                tool_message = Message(
                    role=MessageRole.TOOL,
                    content=serialized_tool_data,
                    name=tool_call.name,
                )
                self.memory.add_message(tool_message)

    def _validate_user_input(self, user_input: Any) -> Optional[str]:
        """Validate user input against type, emptiness, and DoS boundary constraints."""
        if user_input is None:
            return "User input cannot be None."

        if not isinstance(user_input, str):
            return f"User input must be a string, got {type(user_input).__name__}."

        cleaned = user_input.strip()
        if not cleaned:
            return "User input cannot be empty or purely whitespace."

        max_len = self.settings.max_input_length
        if len(cleaned) > max_len:
            return (
                f"User input exceeds maximum length of {max_len} characters "
                f"({len(cleaned)} characters received)."
            )

        return None

    def close(self) -> None:
        """Safely release persistent memory resources."""
        if self.persistent_memory is not None and hasattr(self.persistent_memory, "close"):
            try:
                self.persistent_memory.close()
            except Exception:
                pass
