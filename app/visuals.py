"""Structured visual diagram blocks (```kris-visual ... ```) validation and normalization."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Optional

MAX_VISUAL_BLOCKS = 2
MAX_TITLE_CHARS = 120
MAX_CELL_CHARS = 80
MAX_STEP_TEXT_CHARS = 240
MAX_LABEL_CHARS = 80
MAX_UNIT_CHARS = 30
MAX_WHEN_CHARS = 60

VALID_VISUAL_TYPES: frozenset[str] = frozenset({"steps", "compare", "timeline", "bars", "mindmap"})

VISUAL_SYSTEM_INSTRUCTION = (
    "When a diagram would really help (a process, a comparison, a history, numbers, a topic overview), "
    "add ONE kris-visual block in this exact JSON format; otherwise do not.\n"
    "```kris-visual\n"
    '{"type": "steps|compare|timeline|bars|mindmap", "title": "...", ...}\n'
    "```\n"
    "Types: steps (items:[{title,text}]), compare (columns:[..],rows:[[..]]), "
    "timeline (events:[{when,title,text}]), bars (unit,bars:[{label,value}]), "
    "mindmap (center,branches:[{label,children:[..]}]). Use plain text values only, never markup."
)

_VISUAL_BLOCK_RE = re.compile(r"```kris-visual[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]*>")


def _plain_text(value: Any, limit: int) -> Optional[str]:
    """Convert a scalar value into plain text with markup stripped and length capped."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    raw = str(value)
    no_tags = _HTML_TAG_RE.sub("", raw).replace("<", "").replace(">", "")
    collapsed = " ".join(no_tags.split()).strip()
    if len(collapsed) > limit:
        collapsed = collapsed[:limit].rstrip()
    return collapsed


def _finite_number(value: Any) -> Optional[float | int]:
    """Return numeric value only if it is a finite int/float (rejects bool, NaN, Infinity)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return value


def _strict_json_loads(raw: str) -> Any:
    """Parse JSON while explicitly rejecting NaN, Infinity, and -Infinity constants."""

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Invalid non-finite JSON constant: {token}")

    return json.loads(raw, parse_constant=_reject_constant)


# Small models sometimes open a table row with an extra bracket: ..., [["a", "b"], ...
_DOUBLE_ROW_OPEN_RE = re.compile(r",\s*\[\s*\[(?=\s*\")")
_TRAILING_COMMA_RE = re.compile(r",\s*([\]}])")


def _lenient_json_loads(raw: str) -> Any:
    """Strict parse first; on failure retry once with two narrow, common typo repairs.

    The result still goes through _validate_visual_object, so a repair can never let
    anything through that a correct block could not.
    """
    try:
        return _strict_json_loads(raw)
    except Exception:
        pass
    repaired = _TRAILING_COMMA_RE.sub(r"\1", _DOUBLE_ROW_OPEN_RE.sub(", [", raw))
    if repaired == raw:
        raise ValueError("Invalid kris-visual JSON")
    return _strict_json_loads(repaired)


BROKEN_VISUAL_NOTE = "(A diagram was skipped because its data was incomplete.)"


def _validate_visual_object(data: Any) -> Optional[dict[str, Any]]:
    """Validate and normalize one visual payload dict; return None if invalid."""
    if not isinstance(data, dict):
        return None

    vtype = data.get("type")
    if not isinstance(vtype, str):
        return None
    vtype = vtype.strip().lower()
    if vtype not in VALID_VISUAL_TYPES:
        return None

    out: dict[str, Any] = {"type": vtype}
    if "title" in data and data["title"] is not None:
        title = _plain_text(data["title"], MAX_TITLE_CHARS)
        if title is None:
            return None
        if title:
            out["title"] = title

    if vtype == "steps":
        raw_items = data.get("items")
        if not isinstance(raw_items, list) or not (2 <= len(raw_items) <= 10):
            return None
        items: list[dict[str, str]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                return None
            it_title = _plain_text(entry.get("title"), MAX_LABEL_CHARS)
            it_text = _plain_text(entry.get("text", ""), MAX_STEP_TEXT_CHARS)
            if not it_title or it_text is None:
                return None
            items.append({"title": it_title, "text": it_text})
        out["items"] = items
        return out

    if vtype == "compare":
        raw_cols = data.get("columns")
        raw_rows = data.get("rows")
        if not isinstance(raw_cols, list) or not (2 <= len(raw_cols) <= 5):
            return None
        if not isinstance(raw_rows, list) or not (1 <= len(raw_rows) <= 12):
            return None
        cols: list[str] = []
        for col in raw_cols:
            c = _plain_text(col, MAX_CELL_CHARS)
            if not c:
                return None
            cols.append(c)
        rows: list[list[str]] = []
        for row in raw_rows:
            if not isinstance(row, list) or len(row) != len(cols):
                return None
            clean_row: list[str] = []
            for cell in row:
                c = _plain_text(cell, MAX_CELL_CHARS)
                if c is None:
                    return None
                clean_row.append(c)
            rows.append(clean_row)
        out["columns"] = cols
        out["rows"] = rows
        return out

    if vtype == "timeline":
        raw_events = data.get("events")
        if not isinstance(raw_events, list) or not (2 <= len(raw_events) <= 12):
            return None
        events: list[dict[str, str]] = []
        for ev in raw_events:
            if not isinstance(ev, dict):
                return None
            when = _plain_text(ev.get("when"), MAX_WHEN_CHARS)
            ev_title = _plain_text(ev.get("title"), MAX_TITLE_CHARS)
            ev_text = _plain_text(ev.get("text", ""), MAX_STEP_TEXT_CHARS)
            if not when or not ev_title or ev_text is None:
                return None
            events.append({"when": when, "title": ev_title, "text": ev_text})
        out["events"] = events
        return out

    if vtype == "bars":
        raw_bars = data.get("bars")
        if not isinstance(raw_bars, list) or not (2 <= len(raw_bars) <= 12):
            return None
        unit = ""
        if "unit" in data and data["unit"] is not None:
            parsed_unit = _plain_text(data["unit"], MAX_UNIT_CHARS)
            if parsed_unit is None:
                return None
            unit = parsed_unit
        bars: list[dict[str, Any]] = []
        for bar in raw_bars:
            if not isinstance(bar, dict):
                return None
            label = _plain_text(bar.get("label"), MAX_LABEL_CHARS)
            val = _finite_number(bar.get("value"))
            if not label or val is None:
                return None
            bars.append({"label": label, "value": val})
        out["unit"] = unit
        out["bars"] = bars
        return out

    if vtype == "mindmap":
        center = _plain_text(data.get("center"), MAX_LABEL_CHARS)
        raw_branches = data.get("branches")
        if not center or not isinstance(raw_branches, list) or not (2 <= len(raw_branches) <= 8):
            return None
        branches: list[dict[str, Any]] = []
        for br in raw_branches:
            if not isinstance(br, dict):
                return None
            label = _plain_text(br.get("label"), MAX_LABEL_CHARS)
            raw_children = br.get("children", [])
            if not label or not isinstance(raw_children, list) or len(raw_children) > 6:
                return None
            children: list[str] = []
            for ch in raw_children:
                clean_ch = _plain_text(ch, MAX_LABEL_CHARS)
                if not clean_ch:
                    return None
                children.append(clean_ch)
            branches.append({"label": label, "children": children})
        out["center"] = center
        out["branches"] = branches
        return out

    return None


def _to_plain_text(parsed: Any, raw_body: str) -> str:
    """Convert an invalid or excess kris-visual block into a concise plain-text summary."""
    if isinstance(parsed, dict):
        lines: list[str] = []
        title = _plain_text(parsed.get("title"), MAX_TITLE_CHARS)
        if title:
            lines.append(f"{title}:")
        vtype = str(parsed.get("type") or "").strip().lower()
        if vtype == "steps" and isinstance(parsed.get("items"), list):
            for idx, item in enumerate(parsed["items"][:10], 1):
                if isinstance(item, dict):
                    t = _plain_text(item.get("title"), 80) or ""
                    d = _plain_text(item.get("text"), 160) or ""
                    line = f"{idx}. {t}" + (f" - {d}" if d else "")
                    if line.strip():
                        lines.append(line.strip())
        elif vtype == "compare" and isinstance(parsed.get("columns"), list):
            cols = [c for c in (_plain_text(x, 40) for x in parsed["columns"][:5]) if c]
            if cols:
                lines.append(" | ".join(cols))
            for row in (parsed.get("rows") or [])[:12]:
                if isinstance(row, list):
                    cells = [_plain_text(c, 50) or "" for c in row[:5]]
                    lines.append(" | ".join(cells))
        elif vtype == "timeline" and isinstance(parsed.get("events"), list):
            for ev in parsed["events"][:12]:
                if isinstance(ev, dict):
                    w = _plain_text(ev.get("when"), 40) or ""
                    t = _plain_text(ev.get("title"), 80) or ""
                    d = _plain_text(ev.get("text"), 120) or ""
                    parts = [p for p in (w, t, d) if p]
                    if parts:
                        lines.append("- " + ": ".join(parts[:2]) + (f" ({parts[2]})" if len(parts) > 2 else ""))
        elif vtype == "bars" and isinstance(parsed.get("bars"), list):
            unit = _plain_text(parsed.get("unit"), 20) or ""
            for b in parsed["bars"][:12]:
                if isinstance(b, dict):
                    lbl = _plain_text(b.get("label"), 60)
                    val = _finite_number(b.get("value"))
                    if lbl and val is not None:
                        suffix = f" {unit}" if unit else ""
                        lines.append(f"- {lbl}: {val}{suffix}")
        elif vtype == "mindmap" and isinstance(parsed.get("branches"), list):
            center = _plain_text(parsed.get("center"), 60)
            if center and not lines:
                lines.append(f"{center}:")
            for br in parsed["branches"][:8]:
                if isinstance(br, dict):
                    lbl = _plain_text(br.get("label"), 60)
                    children = [
                        c for c in (_plain_text(ch, 50) for ch in (br.get("children") or [])[:6]) if c
                    ]
                    if lbl:
                        lines.append(f"- {lbl}" + (f": {', '.join(children)}" if children else ""))
        if lines:
            return "\n".join(lines)[:800]

    if parsed is None:
        # Unreadable data: never show raw JSON to the user.
        return BROKEN_VISUAL_NOTE
    cleaned = _plain_text(raw_body.replace("`", ""), 240)
    return cleaned or "[Diagram omitted]"


def validate_visuals(text: str) -> str:
    """Validate and normalize all ```kris-visual``` fenced blocks in text.

    - Keeps at most MAX_VISUAL_BLOCKS valid blocks as normalized JSON fences.
    - Strips HTML/markup from strings, strips unknown keys, caps string lengths.
    - Converts invalid, malformed-JSON, non-finite, unknown-type, out-of-bounds,
      or extra (>2) blocks into short plain-text summaries without kris-visual fences.
    """
    if not isinstance(text, str) or "kris-visual" not in text.lower():
        return text

    kept_count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal kept_count
        body = match.group(1).strip()
        try:
            parsed = _lenient_json_loads(body)
        except Exception:
            parsed = None

        normalized = _validate_visual_object(parsed) if parsed is not None else None
        if normalized is not None and kept_count < MAX_VISUAL_BLOCKS:
            kept_count += 1
            return "```kris-visual\n" + json.dumps(normalized, ensure_ascii=False) + "\n```"

        return _to_plain_text(parsed, body)

    return _VISUAL_BLOCK_RE.sub(_replace, text)
