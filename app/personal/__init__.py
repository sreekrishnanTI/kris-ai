"""Personal assistant features: notes, to-dos and reminders (all stored locally)."""

from app.personal.notifier import ReminderNotifier, show_desktop_popup
from app.personal.store import Note, PersonalStore, Reminder, Todo
from app.personal.timeparse import TimeParseError, parse_when
from app.personal.documents import DocumentAccessError, DocumentLibrary, normalize_folder
from app.personal.tools import (
    DOCUMENT_TOOL_NAMES,
    PERSONAL_TOOL_NAMES,
    create_document_tools,
    create_personal_tools,
    format_due,
)

__all__ = [
    "DOCUMENT_TOOL_NAMES",
    "DocumentAccessError",
    "DocumentLibrary",
    "create_document_tools",
    "normalize_folder",
    "Note",
    "PERSONAL_TOOL_NAMES",
    "PersonalStore",
    "Reminder",
    "ReminderNotifier",
    "TimeParseError",
    "Todo",
    "create_personal_tools",
    "format_due",
    "parse_when",
    "show_desktop_popup",
]
