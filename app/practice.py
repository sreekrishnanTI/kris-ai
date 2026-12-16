"""Real-world scenario practice generator (/practice <topic>)."""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from app.profile import default_profile, profile_instruction, validate_profile
from app.providers.base import Message, MessageRole
from app.research.orchestrator import parse_json_object, research_provider

MIN_QUESTIONS = 1
MAX_QUESTIONS = 5
MAX_TOPIC_CHARS = 200
MAX_SCENARIO_CHARS = 400
MAX_QUESTION_CHARS = 300
MAX_ANSWER_CHARS = 800

_HTML_TAG_RE = re.compile(r"<[^>]*>")

PRACTICE_SYSTEM_TEMPLATE = (
    "You create realistic, real-world scenario practice questions for KRIS AI. "
    "Generate 3 short scenario-based questions about the user's topic, each grounded in a concrete "
    "situation and paired with a clear model answer.\n"
    "{profile_note}\n"
    "Reply with JSON only (plain text strings, never HTML/markup), matching:\n"
    '{{"questions": [{{"scenario": "...", "question": "...", "answer": "..."}}]}}'
)


def _clean_plain(value: Any, limit: int) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    no_tags = _HTML_TAG_RE.sub("", str(value)).replace("<", "").replace(">", "")
    collapsed = " ".join(no_tags.split()).strip()
    if len(collapsed) > limit:
        collapsed = collapsed[:limit].rstrip()
    return collapsed


def validate_practice_data(data: Any) -> dict[str, list[dict[str, str]]]:
    """Validate and normalize structured practice questions payload.

    Enforces:
    - {"questions": [{"scenario", "question", "answer"}]}
    - count between 1 and 5
    - plain text strings only, unknown keys stripped, string lengths capped
    """
    if not isinstance(data, dict):
        raise ValueError("Practice response must be a JSON object.")
    raw_list = data.get("questions")
    if not isinstance(raw_list, list) or not (MIN_QUESTIONS <= len(raw_list) <= MAX_QUESTIONS):
        raise ValueError(f"'questions' must be a list of {MIN_QUESTIONS} to {MAX_QUESTIONS} items.")

    cleaned: list[dict[str, str]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            raise ValueError("Each practice item must be an object.")
        scenario = _clean_plain(item.get("scenario"), MAX_SCENARIO_CHARS)
        question = _clean_plain(item.get("question"), MAX_QUESTION_CHARS)
        answer = _clean_plain(item.get("answer"), MAX_ANSWER_CHARS)
        if not scenario or not question or not answer:
            raise ValueError("Each practice item needs non-empty scenario, question, and answer text.")
        cleaned.append({"scenario": scenario, "question": question, "answer": answer})
    return {"questions": cleaned}


def parse_practice_response(raw_text: str) -> dict[str, list[dict[str, str]]]:
    """Extract JSON from a model response and validate practice questions."""
    parsed = parse_json_object(raw_text or "")
    if parsed is None:
        raise ValueError("Could not make practice questions this time: the model did not answer in the expected format. Try again, or try a shorter topic.")
    return validate_practice_data(parsed)


def build_practice_messages(
    topic: str,
    profile: Optional[Mapping[str, Any]] = None,
) -> list[Message]:
    """Build system + user messages for the local chat model."""
    clean_topic = " ".join(str(topic or "").split())[:MAX_TOPIC_CHARS]
    if not clean_topic:
        raise ValueError("Practice topic cannot be empty.")
    prof = validate_profile(profile, strict=False) if profile is not None else default_profile()
    note = profile_instruction(prof, include_interests=True, include_scenarios=True, spoken=False)
    system = PRACTICE_SYSTEM_TEMPLATE.format(profile_note=note)
    return [
        Message(role=MessageRole.SYSTEM, content=system),
        Message(role=MessageRole.USER, content=f"Topic: {clean_topic}"),
    ]


def format_practice_text(
    questions: list[dict[str, str]],
    *,
    topic: str = "",
) -> str:
    """Format questions first, then answers after 'Answers:', for CLI and plain-text chat reply."""
    lines: list[str] = []
    if topic.strip():
        lines.append(f"Practice: {topic.strip()}")
        lines.append("")
    for idx, q in enumerate(questions, 1):
        lines.append(f"{idx}. Scenario: {q['scenario']}")
        lines.append(f"   Question: {q['question']}")
        lines.append("")
    lines.append("Answers:")
    for idx, q in enumerate(questions, 1):
        lines.append(f"{idx}. {q['answer']}")
    return "\n".join(lines).strip()


def generate_practice(
    provider: Any,
    topic: str,
    profile: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Call the local chat model (no tools, never automatic cloud) and return validated practice data."""
    messages = build_practice_messages(topic, profile)
    chat_model = research_provider(provider)
    try:
        resp = chat_model.generate_response(messages, tools=None)
    except TypeError:
        resp = chat_model.generate_response(messages)
    raw = resp.content if isinstance(getattr(resp, "content", None), str) else ""
    validated = parse_practice_response(raw)
    model_name = getattr(chat_model, "model", "") or getattr(provider, "model", "")
    return {
        "questions": validated["questions"],
        "text": format_practice_text(validated["questions"], topic=" ".join(topic.split())[:MAX_TOPIC_CHARS]),
        "model": model_name,
    }
