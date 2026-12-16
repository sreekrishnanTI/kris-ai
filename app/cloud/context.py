"""Context builder for optional cloud brain requests.

Ensures only a clean, bounded slice of recent user/assistant dialogue is ever
eligible for cloud transmission: local files, attachments, document text, tool
payloads, persistent memory, preferences, notes, reminders, and to-dos are excluded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from app.profile import default_profile, profile_instruction
from app.providers.base import InvalidRequestError, Message, MessageRole
from app.visuals import VISUAL_SYSTEM_INSTRUCTION

CLOUD_SYSTEM_PROMPT = (
    "You are answering a single deep question for the user. "
    "Answer directly and clearly. "
    "Do not invent citations, links, files, or facts you are unsure of."
)

MAX_CLOUD_HISTORY_MESSAGES = 10

_EXCLUDED_SUBSTRINGS = (
    "[Attached file:",
    "- read it with read_document]",
    "[attached:",
    "<document_text>",
    "</document_text>",
    "[PERSISTENT MEMORY CONTEXT]",
    "[END PERSISTENT MEMORY CONTEXT]",
    "USER PREFERENCES:",
    "RELEVANT MEMORIES",
    "[unverified_past_conversation]",
    "UPCOMING REMINDERS:",
    "Reminders today (",
    "Overdue to-dos (",
    "To-dos due today (",
    "Saved note [",
    "Added to-do [",
    "Reminder [",
)

_EXCLUDED_COMMAND_PREFIXES = (
    "/note",
    "/notes",
    "/delnote",
    "/todo",
    "/todos",
    "/done",
    "/deltodo",
    "/remind",
    "/reminders",
    "/cancel",
    "/snooze",
    "/today",
    "/allow",
    "/disallow",
    "/folders",
    "/docs",
)


@dataclass(frozen=True)
class CloudPreview:
    """Summary shown to the user before confirming a cloud request."""

    model: str
    label: str
    chars: int
    history: int
    fallback_models: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "label": self.label,
            "chars": self.chars,
            "history": self.history,
            "fallback_models": list(self.fallback_models),
        }

    def format_text(self) -> str:
        hist_label = (
            "no earlier messages"
            if self.history == 0
            else f"{self.history} recent chat message" + ("s" if self.history != 1 else "")
        )
        models_label = self.model
        if self.fallback_models:
            models_label += " (fallback: " + ", ".join(self.fallback_models) + ")"
        return (
            f"Send this question to cloud ({self.label} · {models_label})?\n"
            f"  Payload: {self.chars} characters ({hist_label}; "
            f"no files, notes, reminders, or saved memory)."
        )


def _is_eligible_history_message(msg: Any) -> bool:
    """Return True only for plain chat messages safe to include in cloud context."""
    if not isinstance(msg, Message):
        return False
    if msg.role not in (MessageRole.USER, MessageRole.ASSISTANT):
        return False
    if msg.name is not None:
        return False
    content = msg.content or ""
    if not content.strip():
        return False
    lowered = content.strip().lower()
    if any(lowered.startswith(prefix) for prefix in _EXCLUDED_COMMAND_PREFIXES):
        return False
    if any(marker in content for marker in _EXCLUDED_SUBSTRINGS):
        return False
    return True


def _turns_without_tools(messages: Sequence[Any]) -> list[Any]:
    """Drop every turn (a user message and the replies after it) in which a tool ran.

    A reply written after a tool may summarise a private document, a note or a reminder without carrying
    any marker, so the whole turn stays on this PC.
    """
    turns: list[list[Any]] = []
    for msg in messages:
        if getattr(msg, "role", None) == MessageRole.USER or not turns:
            turns.append([])
        turns[-1].append(msg)
    kept: list[Any] = []
    for turn in turns:
        used_tool = any(getattr(m, "role", None) == MessageRole.TOOL or getattr(m, "name", None) for m in turn)
        if not used_tool:
            kept.extend(turn)
    return kept


def history_preview(messages: Sequence[Message], width: int = 140) -> list[dict[str, str]]:
    """Short excerpts of the chat messages a cloud request includes, so the user sees exactly what goes."""
    out = []
    for msg in messages:
        if msg.role in (MessageRole.USER, MessageRole.ASSISTANT):
            text = " ".join(msg.content.split())
            out.append({"role": msg.role.value, "text": text if len(text) <= width else text[: width - 1] + "…"})
    return out


def build_cloud_messages(
    question: str,
    recent_messages: Sequence[Message],
    n: int,
    *,
    model: str = "",
    label: str = "",
    fallback_models: tuple[str, ...] = (),
    profile: Optional[Mapping[str, Any]] = None,
) -> tuple[list[Message], CloudPreview]:
    """Build sanitized messages and confirmation preview for a cloud /deep request."""
    cleaned_question = (question or "").strip()
    if not cleaned_question:
        raise InvalidRequestError("Question cannot be empty.")

    limit = max(0, min(MAX_CLOUD_HISTORY_MESSAGES, int(n)))

    eligible_history: list[Message] = [
        Message(role=msg.role, content=msg.content)
        for msg in _turns_without_tools(recent_messages or ())
        if _is_eligible_history_message(msg)
    ]
    selected_history = eligible_history[-limit:] if limit > 0 else []

    # Privacy: never send personal interests or scenarios to cloud; only language, level, length.
    prof_note = profile_instruction(
        profile if profile is not None else default_profile(),
        include_interests=False,
        include_scenarios=False,
        spoken=False,
    )
    system_prompt = "\n\n".join([CLOUD_SYSTEM_PROMPT, prof_note, VISUAL_SYSTEM_INSTRUCTION])

    messages: list[Message] = [
        Message(role=MessageRole.SYSTEM, content=system_prompt),
        *selected_history,
        Message(role=MessageRole.USER, content=cleaned_question),
    ]

    total_chars = sum(len(m.content) for m in messages)
    preview = CloudPreview(
        model=model,
        label=label,
        chars=total_chars,
        history=len(selected_history),
        fallback_models=tuple(fallback_models),
    )
    return messages, preview
