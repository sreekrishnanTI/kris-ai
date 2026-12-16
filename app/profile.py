"""User answer profile preferences stored locally in PersonalStore meta.

Controls tone, language, depth, scenarios, and personal interests across chat,
research, /now, /practice, live mode (without interests), and /deep (only
language, level, and length are ever sent to optional cloud providers).
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional

PROFILE_META_KEY = "answer_profile"

VALID_LANGUAGES: tuple[str, ...] = ("en", "ml", "both")
VALID_LEVELS: tuple[str, ...] = ("beginner", "intermediate", "expert")
VALID_LENGTHS: tuple[str, ...] = ("short", "normal", "detailed")

MAX_INTERESTS = 8
MAX_INTEREST_CHARS = 50
_TAG_RE = re.compile(r"<[^>]*>")


def default_profile() -> dict[str, Any]:
    """Return a fresh copy of the default answer profile."""
    return {
        "language": "en",
        "level": "intermediate",
        "length": "normal",
        "interests": [],
        "scenarios": True,
    }


def _clean_interest(item: str) -> str:
    no_tags = _TAG_RE.sub("", item).replace("<", "").replace(">", "")
    collapsed = " ".join(no_tags.split()).strip()
    if len(collapsed) > MAX_INTEREST_CHARS:
        collapsed = collapsed[:MAX_INTEREST_CHARS].rstrip()
    return collapsed


def _normalize_interests(raw: Any, *, strict: bool) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        if strict:
            raise ValueError("'interests' must be a list of short text strings.")
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            if strict:
                raise ValueError("Each interest must be a string.")
            continue
        cleaned = _clean_interest(item)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= MAX_INTERESTS:
            break
    return out


def validate_profile(
    data: Any,
    *,
    base: Optional[Mapping[str, Any]] = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Validate and normalize an answer profile dict, ignoring unknown keys.

    Args:
        data: Candidate partial or full profile mapping.
        base: Existing profile to merge partial updates onto (defaults to default_profile()).
        strict: When True, invalid values/types for known keys raise ValueError;
            when False, invalid fields safely fall back to base/defaults.
    """
    result = default_profile() if base is None else validate_profile(base, base=None, strict=False)
    if not isinstance(data, Mapping):
        if strict:
            raise ValueError("Profile must be a JSON object.")
        return result

    if "language" in data:
        val = data["language"]
        norm = val.strip().lower() if isinstance(val, str) else ""
        if norm in VALID_LANGUAGES:
            result["language"] = norm
        elif strict:
            raise ValueError(f"Invalid language '{val}'. Choose one of: {', '.join(VALID_LANGUAGES)}.")

    if "level" in data:
        val = data["level"]
        norm = val.strip().lower() if isinstance(val, str) else ""
        if norm in VALID_LEVELS:
            result["level"] = norm
        elif strict:
            raise ValueError(f"Invalid level '{val}'. Choose one of: {', '.join(VALID_LEVELS)}.")

    if "length" in data:
        val = data["length"]
        norm = val.strip().lower() if isinstance(val, str) else ""
        if norm in VALID_LENGTHS:
            result["length"] = norm
        elif strict:
            raise ValueError(f"Invalid length '{val}'. Choose one of: {', '.join(VALID_LENGTHS)}.")

    if "interests" in data:
        result["interests"] = _normalize_interests(data["interests"], strict=strict)

    if "scenarios" in data:
        val = data["scenarios"]
        if isinstance(val, bool):
            result["scenarios"] = val
        elif strict:
            raise ValueError("'scenarios' must be true or false.")

    return result


def load_profile(store: Any) -> dict[str, Any]:
    """Load the answer profile from PersonalStore meta, or return defaults."""
    if store is None:
        return default_profile()
    try:
        raw = store.get_meta(PROFILE_META_KEY)
    except Exception:
        return default_profile()
    if not raw:
        return default_profile()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return default_profile()
    return validate_profile(parsed, strict=False)


def save_profile(store: Any, updates: Mapping[str, Any]) -> dict[str, Any]:
    """Validate partial or full updates, persist as JSON in PersonalStore meta, and return the result."""
    if store is None:
        raise ValueError("Personal store is not available.")
    current = load_profile(store)
    validated = validate_profile(updates, base=current, strict=True)
    store.set_meta(PROFILE_META_KEY, json.dumps(validated, ensure_ascii=False))
    return validated


def parse_interests_text(text: str) -> list[str]:
    """Parse a comma-separated interests string from CLI into a validated list."""
    cleaned = (text or "").strip()
    if cleaned.lower() in {"clear", "none", "off", "-"}:
        return []
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    return _normalize_interests(parts, strict=True)


def profile_instruction(
    profile: Optional[Mapping[str, Any]],
    *,
    include_interests: bool = True,
    include_scenarios: bool = True,
    spoken: bool = False,
) -> str:
    """Render one short system-prompt paragraph describing the user's answer preferences."""
    prof = validate_profile(profile, strict=False) if profile is not None else default_profile()

    lang_map = {
        "en": "Reply in English.",
        "ml": "Reply in Malayalam.",
        "both": "Reply in Malayalam while keeping English technical terms.",
    }
    level_map = {
        "beginner": "Explain at a beginner level using simple, clear terms.",
        "intermediate": "Explain at an intermediate level with clear, practical depth.",
        "expert": "Explain at an expert level with concise technical precision.",
    }
    length_map = {
        "short": "Keep the answer short and focused.",
        "normal": "Give a clear, normal-length answer.",
        "detailed": "Give a thorough, detailed explanation.",
    }

    sentences = [lang_map[prof["language"]], level_map[prof["level"]]]
    if spoken:
        sentences.append(
            f"Keep a {prof['length']} style when helpful, while always keeping spoken replies to "
            "1 to 3 short sentences unless asked for more."
        )
    else:
        sentences.append(length_map[prof["length"]])

    if include_scenarios and prof["scenarios"]:
        sentences.append("Include brief real-world examples when helpful.")

    if include_interests and prof["interests"]:
        sentences.append(
            "When choosing examples or analogies, relate them to the user's interests when relevant: "
            + ", ".join(prof["interests"])
            + "."
        )

    return " ".join(sentences)


def format_profile_display(profile: Mapping[str, Any]) -> str:
    """Format the profile cleanly for CLI display."""
    prof = validate_profile(profile, strict=False)
    interests = ", ".join(prof["interests"]) if prof["interests"] else "(none)"
    scenarios = "on" if prof["scenarios"] else "off"
    lang_desc = {
        "en": "en (English)",
        "ml": "ml (Malayalam)",
        "both": "both (Malayalam with English technical terms)",
    }[prof["language"]]
    return "\n".join(
        [
            "ANSWER PROFILE:",
            f"  Language:  {lang_desc}",
            f"  Level:     {prof['level']}",
            f"  Length:    {prof['length']}",
            f"  Interests: {interests}",
            f"  Scenarios: {scenarios}",
            "",
            "Update with:",
            "  /profile language en|ml|both",
            "  /profile level beginner|intermediate|expert",
            "  /profile length short|normal|detailed",
            "  /profile interests video editing, AI engineering   (or: /profile interests clear)",
            "  /profile scenarios on|off",
        ]
    )
