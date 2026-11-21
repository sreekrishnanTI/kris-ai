"""Daily-life assistant tools: notes, to-dos and reminders.

All tools act only on the user's own local PersonalStore. Adding and completing
items is LEVEL_1 (safe, reversible, user-owned data); listing is LEVEL_0. No
tool can delete data; deletion is left to the human.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from app.personal.store import MAX_ITEM_LENGTH, MAX_NOTE_LENGTH, PersonalStore
from app.personal.timeparse import TimeParseError, parse_when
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


class AddReminderTool(BaseTool):
    def __init__(self, store: PersonalStore) -> None:
        super().__init__(
            name="add_reminder",
            description="Schedule a reminder; KRIS will pop up a notification at that time. " + WHEN_HELP,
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

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        reminder = self.store.add_reminder(arguments["text"], _resolve_when(arguments["when"]))
        return {
            "status": "scheduled",
            "id": reminder.id,
            "text": reminder.text,
            "when": format_due(reminder.due_at),
            "from_now": _from_now(reminder.due_at),
        }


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
            "reminders": [{"id": r.id, "text": r.text, "when": format_due(r.due_at)} for r in reminders],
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
    def __init__(self, library: Any) -> None:
        super().__init__(
            name="search_documents",
            description="Find the user's documents whose text contains all the given words.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "maxLength": 200}},
                "required": ["query"],
                "additionalProperties": False,
            },
        )
        self.library = library

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.personal.documents import DocumentAccessError

        try:
            hits = self.library.search(arguments["query"])
        except DocumentAccessError as exc:
            raise ToolValidationError(str(exc)) from None
        return {"count": len(hits), "matches": hits}


DOCUMENT_TOOL_NAMES = frozenset({"list_documents", "read_document", "search_documents"})


def create_document_tools(library: Any) -> list[BaseTool]:
    return [ListDocumentsTool(library), ReadDocumentTool(library), SearchDocumentsTool(library)]


PERSONAL_TOOL_CLASSES = (
    AddNoteTool,
    SearchNotesTool,
    AddTodoTool,
    ListTodosTool,
    CompleteTodoTool,
    AddReminderTool,
    ListRemindersTool,
    CancelReminderTool,
)

PERSONAL_TOOL_NAMES = frozenset(
    {"add_note", "search_notes", "add_todo", "list_todos", "complete_todo",
     "add_reminder", "list_reminders", "cancel_reminder"}
)


def create_personal_tools(store: PersonalStore) -> list[BaseTool]:
    return [cls(store) for cls in PERSONAL_TOOL_CLASSES]
