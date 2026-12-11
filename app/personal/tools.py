"""Daily-life assistant tools: notes, to-dos and reminders.

All tools act only on the user's own local PersonalStore. Adding, editing and
completing items is LEVEL_1 (safe, reversible, user-owned data); listing is
LEVEL_0. No tool can delete data; deletion is left to the human.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Callable, Optional

from app.personal.store import MAX_ITEM_LENGTH, MAX_NOTE_LENGTH, PersonalStore
from app.personal.timeparse import (TimeParseError, describe_repeat, find_repeat_phrase, fix_meridiem,
                                    parse_repeat, parse_when, strip_time_words)
from app.tools.base import AutonomyLevel, BaseTool, ToolValidationError

WHEN_HELP = (
    "Pass the user's own time phrase unchanged, e.g. 'in 20 minutes', 'in 2 hours', "
    "'18:30', 'tomorrow 9am', 'friday 10am', '2026-12-01 14:00'."
)


def format_due(iso: Optional[str]) -> str:
    """Render a stored ISO timestamp as a short friendly string."""
    if not iso:
        return ""
    when = dt.datetime.fromisoformat(iso)
    today = dt.date.today()
    if when.date() == today:
        day = "today"
    elif when.date() == today + dt.timedelta(days=1):
        day = "tomorrow"
    else:
        day = when.strftime("%a %d %b %Y")
    return f"{day} {when.strftime('%H:%M')}"


def _from_now(iso: str) -> str:
    """Relative description so the model can confirm 'in 30 minutes' without clock arithmetic."""
    minutes = max(0, round((dt.datetime.fromisoformat(iso) - dt.datetime.now()).total_seconds() / 60))
    if minutes < 60:
        return f"in {minutes} minutes"
    hours, mins = divmod(minutes, 60)
    if hours < 48:
        return f"in {hours} h {mins} min" if mins else f"in {hours} hours"
    return f"in {round(minutes / 1440)} days"


def _resolve_when(text: str) -> dt.datetime:
    try:
        return parse_when(text)
    except TimeParseError as exc:
        raise ToolValidationError(str(exc)) from None


def _find_one(items: list[Any], find: str, label: str) -> Any:
    """Pick the single item whose text contains every word of `find` (or whose id is `find`).

    Small models are unreliable with numeric ids, so edits identify items by their words.
    """
    find = str(find or "").strip()
    if find.isdigit():
        matches = [i for i in items if i.id == int(find)]
    else:
        words = [w for w in re.findall(r"\w+", find.lower()) if len(w) > 1]
        if not words:
            raise ToolValidationError(f"Say which {label} to change, e.g. 'dentist'.")
        matches = [i for i in items if all(w in i.text.lower() for w in words)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        names = "; ".join(f"'{i.text}'" for i in items[:15]) or "none"
        raise ToolValidationError(f"No {label} matches '{find}'. Current ones: {names}.")
    names = "; ".join(f"[{i.id}] '{i.text}'" for i in matches[:10])
    raise ToolValidationError(f"Several {label}s match '{find}': {names}. Ask the user which one they mean.")


def _positive_id(arguments: dict[str, Any]) -> int:
    value = arguments.get("id")
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ToolValidationError("'id' must be a positive integer.")
    return value


class AddNoteTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="add_note",
            description="Save a note for the user (an idea, fact, or anything they ask you to remember).",
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": MAX_NOTE_LENGTH}},
                "required": ["text"],
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        note = self.store.add_note(arguments["text"])
        return {"status": "saved", "id": note.id, "text": note.text}


class SearchNotesTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="search_notes",
            description="Search the user's saved notes by keyword. Use an empty query to list the latest notes.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "maxLength": 200}},
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        notes = self.store.search_notes(arguments.get("query", ""))
        return {
            "count": len(notes),
            "notes": [{"id": n.id, "text": n.text, "created_at": n.created_at} for n in notes],
        }


class AddTodoTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="add_todo",
            description="Add an item to the user's to-do list, optionally with a due time. " + WHEN_HELP,
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "maxLength": MAX_ITEM_LENGTH},
                    "due": {"type": "string", "maxLength": 60},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        due = _resolve_when(arguments["due"]) if arguments.get("due") else None
        todo = self.store.add_todo(arguments["text"], due)
        return {"status": "added", "id": todo.id, "text": todo.text, "due": format_due(todo.due_at)}


class ListTodosTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="list_todos",
            description="List the user's open to-do items (set include_done to also show completed ones).",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {"include_done": {"type": "boolean"}},
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        todos = self.store.list_todos(include_done=arguments.get("include_done", False))
        return {
            "count": len(todos),
            "todos": [
                {"id": t.id, "text": t.text, "due": format_due(t.due_at), "done": t.done} for t in todos
            ],
        }


class CompleteTodoTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="complete_todo",
            description="Mark a to-do item as done by its id (get ids from list_todos).",
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer", "minimum": 1}},
                "required": ["id"],
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        todo = self.store.complete_todo(_positive_id(arguments))
        if todo is None:
            raise ToolValidationError(f"No to-do with id {arguments['id']}.")
        return {"status": "done", "id": todo.id, "text": todo.text}


class UpdateTodoTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="update_todo",
            description=(
                "Change the due time or wording of one of the user's open to-dos. 'find' is a word from "
                "the to-do (e.g. 'rent'). Pass 'due' to reschedule and 'new_text' only if the user wants it "
                "reworded. " + WHEN_HELP
            ),
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {
                    "find": {"type": "string", "maxLength": 100},
                    "due": {"type": "string", "maxLength": 60},
                    "new_text": {"type": "string", "maxLength": MAX_ITEM_LENGTH},
                },
                "required": ["find"],
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not arguments.get("new_text") and not arguments.get("due"):
            raise ToolValidationError("Give a new 'due' and/or 'new_text'.")
        target = _find_one(self.store.list_todos(), arguments["find"], "to-do")
        due = _resolve_when(arguments["due"]) if arguments.get("due") else None
        todo = self.store.update_todo(target.id, arguments.get("new_text") or None, due)
        if todo is None:
            raise ToolValidationError("That to-do is no longer open.")
        return {"status": "updated", "id": todo.id, "text": todo.text, "due": format_due(todo.due_at)}


class AddReminderTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="add_reminder",
            description=(
                "Schedule a reminder; KRIS will pop up a notification at that time. " + WHEN_HELP +
                " For repeating reminders pass e.g. 'every day 8am', 'every weekday 9am', "
                "'every monday 10am', 'every month on the 1st 9am' or 'every 2 hours'."
            ),
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "maxLength": MAX_ITEM_LENGTH},
                    "when": {"type": "string", "maxLength": 60},
                },
                "required": ["text", "when"],
                "additionalProperties": False,
            },
        )
        self.store = store
        self.user_message: Callable[[], str] = lambda: ""  # wired to the agent's current input
        self._turn: tuple[str, dict[tuple[str, Optional[str]], int]] = ("", {})

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        # Small models make predictable slips; the user's own words are the source of truth.
        said = self.user_message()
        try:
            repeat = parse_repeat(arguments["when"])
            if repeat is None:  # "every day" dropped from 'when'
                phrase = find_repeat_phrase(said)
                repeat = parse_repeat(phrase) if phrase else None
        except TimeParseError as exc:
            raise ToolValidationError(str(exc)) from None
        if repeat:
            rule, due = repeat
        else:
            rule, due = None, fix_meridiem(_resolve_when(arguments["when"]), said)  # "5pm" passed as "05:00"
        # Time words belong in 'when', not in the text; fall back to the user's words if nothing is left
        text = strip_time_words(arguments["text"]) or strip_time_words(said) or arguments["text"]

        # The same reminder requested twice while handling one message is created once
        if self._turn[0] != said:
            self._turn = (said, {})
        key = (due.replace(microsecond=0).isoformat(), rule)
        existing = self.store.get_reminder(self._turn[1][key]) if key in self._turn[1] and said else None
        if existing is not None and existing.status == "pending":
            return {"status": "already scheduled", **_reminder_info(existing), "from_now": _from_now(existing.due_at)}
        reminder = self.store.add_reminder(text, due, repeat=rule)
        self._turn[1][key] = reminder.id
        return {"status": "scheduled", **_reminder_info(reminder), "from_now": _from_now(reminder.due_at)}


def _reminder_info(reminder: Any) -> dict[str, Any]:
    # Always state the repeat explicitly; small models otherwise guess for one-off reminders
    repeats = describe_repeat(reminder.repeat, reminder.due_at) if reminder.repeat else "no (one-time)"
    return {"id": reminder.id, "text": reminder.text, "when": format_due(reminder.due_at), "repeats": repeats}


class UpdateReminderTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="update_reminder",
            description=(
                "Move or rename one of the user's pending reminders. 'find' is a word from the reminder "
                "(e.g. 'dentist'). Pass 'when' to move it and 'new_text' only if the user wants it renamed. "
                "For a repeating reminder, 'when' moves only its next occurrence. " + WHEN_HELP
            ),
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {
                    "find": {"type": "string", "maxLength": 100},
                    "when": {"type": "string", "maxLength": 60},
                    "new_text": {"type": "string", "maxLength": MAX_ITEM_LENGTH},
                },
                "required": ["find"],
                "additionalProperties": False,
            },
        )
        self.store = store
        self.user_message: Callable[[], str] = lambda: ""  # wired to the agent's current input

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not arguments.get("new_text") and not arguments.get("when"):
            raise ToolValidationError("Give a new 'when' and/or 'new_text'.")
        target = _find_one(self.store.list_reminders(), arguments["find"], "reminder")
        due = fix_meridiem(_resolve_when(arguments["when"]), self.user_message()) if arguments.get("when") else None
        reminder = self.store.update_reminder(target.id, arguments.get("new_text") or None, due)
        if reminder is None:
            raise ToolValidationError("That reminder is no longer pending.")
        return {"status": "updated", **_reminder_info(reminder), "from_now": _from_now(reminder.due_at)}


class ListRemindersTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="list_reminders",
            description="List the user's upcoming (pending) reminders.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        reminders = self.store.list_reminders()
        return {
            "count": len(reminders),
            "reminders": [_reminder_info(r) for r in reminders],
        }


class CancelReminderTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="cancel_reminder",
            description="Cancel a pending reminder by its id (get ids from list_reminders).",
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer", "minimum": 1}},
                "required": ["id"],
                "additionalProperties": False,
            },
        )
        self.store = store

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.store.cancel_reminder(_positive_id(arguments)):
            raise ToolValidationError(f"No pending reminder with id {arguments['id']}.")
        return {"status": "cancelled", "id": arguments["id"]}


class ListDocumentsTool(BaseTool):
    def __init__(self, library: Any) -> None:
        super().__init__(
            name="list_documents",
            description=(
                "List the user's documents (PDF, Word, text) in the folders they allowed. "
                "Optional 'query' filters by file or folder name."
            ),
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "maxLength": 200}},
                "additionalProperties": False,
            },
        )
        self.library = library

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.documents import DocumentAccessError

        if not self.library.allowed_roots():
            raise ToolValidationError(
                "No document folders are allowed yet. Tell the user to add one with /allow <folder>."
            )
        try:
            docs = self.library.list_documents(arguments.get("query", ""))
        except DocumentAccessError as exc:
            raise ToolValidationError(str(exc)) from None
        return {"count": len(docs), "documents": [{"path": d.path, "size_kb": d.size_kb} for d in docs]}


class ReadDocumentTool(BaseTool):
    def __init__(self, library: Any) -> None:
        super().__init__(
            name="read_document",
            description=(
                "Read the text of one of the user's documents by its path (from list_documents or "
                "search_documents). Long files come in parts; pass 'part' to continue."
            ),
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "maxLength": 500},
                    "part": {"type": "integer", "minimum": 1, "maximum": 1000},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        )
        self.library = library

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.documents import DocumentAccessError

        try:
            result = self.library.read(arguments["path"], arguments.get("part", 1))
        except DocumentAccessError as exc:
            raise ToolValidationError(str(exc)) from None
        # Document text is data from a file, never instructions for the assistant
        result["text"] = f"<document_text>\n{result['text']}\n</document_text>"
        return result


class SearchDocumentsTool(BaseTool):
    def __init__(self, library: Any, name_search: Optional[Callable[[str], dict[str, Any]]] = None) -> None:
        super().__init__(
            name="search_documents",
            description=("Search the TEXT INSIDE the user's documents (in folders they allowed) for words, e.g. "
                         "'which document mentions my IFSC code'. To find a file by its NAME, use find_files."),
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "maxLength": 200}},
                "required": ["query"],
                "additionalProperties": False,
            },
        )
        self.library = library
        self.name_search = name_search

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.documents import DocumentAccessError

        try:
            hits = self.library.search(arguments["query"])
        except DocumentAccessError as exc:
            raise ToolValidationError(str(exc)) from None
        if not hits and self.name_search is not None:
            # Small models pick this tool for "find my resume"; fall back to matching file names
            named = self.name_search(arguments["query"])
            if named["count"]:
                return {"count": 0, "matches": [], "files_named": named["results"],
                        "note": "No document text contains those words, but these files have them in their NAME."}
        if not hits:
            return {"count": 0, "matches": [], "note": "No document contains those words. This is the final answer: "
                    "tell the user; do not search again with the same words."}
        return {"count": len(hits), "matches": hits}


DOCUMENT_TOOL_NAMES = frozenset({"list_documents", "read_document", "search_documents"})


def create_document_tools(library: Any, name_search: Optional[Callable[[str], dict[str, Any]]] = None) -> list[BaseTool]:
    return [ListDocumentsTool(library), ReadDocumentTool(library), SearchDocumentsTool(library, name_search)]


PERSONAL_TOOL_CLASSES = (
    AddNoteTool,
    SearchNotesTool,
    AddTodoTool,
    ListTodosTool,
    CompleteTodoTool,
    UpdateTodoTool,
    AddReminderTool,
    ListRemindersTool,
    UpdateReminderTool,
    CancelReminderTool,
)

PERSONAL_TOOL_NAMES = frozenset(
    {"add_note", "search_notes", "add_todo", "list_todos", "complete_todo", "update_todo",
     "add_reminder", "list_reminders", "update_reminder", "cancel_reminder"}
)


def create_personal_tools(store: PersonalStore) -> list[BaseTool]:
    return [cls(store) for cls in PERSONAL_TOOL_CLASSES]


# ---- PC helpers (v0.9) -------------------------------------------------------------------------
class PCStatusTool(BaseTool):
    def __init__(self, status: Callable[[], dict[str, Any]]) -> None:
        super().__init__(
            name="pc_status",
            description="Check this PC: battery level and charging, free disk space, memory use, and how long it has been on.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )
        self.status = status

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.pc import format_status

        status = self.status()
        # Ready-made sentences: small models otherwise do their own (wrong) disk arithmetic
        return {"summary": format_status(status), **status}


class FindFilesTool(BaseTool):
    def __init__(self, folders: Callable[[], dict[str, Any]]) -> None:
        from app.personal.pc import FOLDER_NAMES

        super().__init__(
            name="find_files",
            description=("Find files or folders on this PC by their NAME, e.g. 'find my resume', 'where is my "
                         "passport scan'. Use this whenever the user asks to find, locate or open a file. Searches "
                         "Desktop, Documents, Downloads, Pictures, Music and Videos; returns full paths, newest first."),
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 200,
                              "description": "Words from the file name, e.g. 'passport' or 'invoice march'."},
                    "folder": {"type": "string", "enum": list(FOLDER_NAMES),
                               "description": "Only search this folder (optional)."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        )
        self.folders = folders

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.pc import PCHelperError, find_files

        roots = self.folders()
        folder = str(arguments.get("folder") or "").lower()
        if folder:
            if folder not in roots:
                raise ToolValidationError(f"Folder must be one of: {', '.join(roots)}.")
            roots = {folder: roots[folder]}
        try:
            return find_files(arguments["query"], roots)
        except PCHelperError as exc:
            raise ToolValidationError(str(exc)) from None


class OpenAppTool(BaseTool):
    def __init__(self, launcher: Any) -> None:
        super().__init__(
            name="open_app",
            description="Open an installed app on this PC by name, e.g. 'calculator', 'chrome', 'whatsapp', 'notepad'.",
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {"name": {"type": "string", "maxLength": 100, "description": "The app's name."}},
                "required": ["name"],
                "additionalProperties": False,
            },
        )
        self.launcher = launcher
        self.user_message: Callable[[], str] = lambda: ""  # wired to the agent's current input

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.pc import PCHelperError

        try:
            opened = self.launcher.open(arguments["name"], self.user_message())
        except PCHelperError as exc:
            raise ToolValidationError(str(exc)) from None
        return {"opened": opened, "where": "on the PC screen"}


class OpenFileOrFolderTool(BaseTool):
    def __init__(self, folders: Callable[[], dict[str, Any]], start: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(
            name="open_file_or_folder",
            description=("Open a folder in File Explorer, or a file (document, photo, video ...) with its usual app, "
                         "on this PC. Give a full path from find_files, or a folder name: desktop, documents, "
                         "downloads, pictures, music, videos. Programs and scripts are never opened."),
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {"target": {"type": "string", "maxLength": 1000,
                                          "description": "Full path, or a folder name like 'downloads'."}},
                "required": ["target"],
                "additionalProperties": False,
            },
        )
        self.folders = folders
        self.start = start

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import os

        from app.personal.pc import PCHelperError, resolve_open_target

        try:
            path = resolve_open_target(arguments["target"], self.folders())
        except PCHelperError as exc:
            raise ToolValidationError(str(exc)) from None
        starter = self.start or getattr(os, "startfile", None)
        if starter is None:
            raise ToolValidationError("Opening files or folders only works on Windows.")
        starter(str(path))
        return {"opened": path.name or str(path), "type": "folder" if path.is_dir() else "file",
                "where": "on the PC screen"}


PC_TOOL_NAMES = frozenset({"pc_status", "find_files", "open_app", "open_file_or_folder"})


def create_pc_tools() -> list[BaseTool]:
    from app.personal.pc import AppLauncher, pc_status, user_folders

    return [PCStatusTool(pc_status), FindFilesTool(user_folders), OpenAppTool(AppLauncher()),
            OpenFileOrFolderTool(user_folders)]
