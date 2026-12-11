"""PC helpers: battery/disk/memory status, finding files, opening apps, folders and files.

Everything here reads this PC locally; nothing is sent anywhere. Nothing here changes,
moves or deletes files. Opening is limited on purpose:
- apps only from the Windows Start menu list (never uninstallers),
- files only with their normal app, and never programs or scripts (.exe, .bat, .ps1, ...),
  so a file name the model picked up from a document or web page cannot run code.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

MAX_FIND_RESULTS = 20
MAX_FIND_SECONDS = 8.0
MAX_FIND_ENTRIES = 200_000
APP_LIST_SECONDS = 600  # re-read the Start menu list every 10 minutes (new installs)
# Never opened as files: anything Windows would run as a program or script
BLOCKED_EXTENSIONS = frozenset({
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".msi", ".msp", ".scr", ".pif", ".cpl", ".msc", ".hta", ".jar", ".lnk", ".url", ".reg", ".inf",
    ".dll", ".sys", ".appx", ".msix", ".application", ".gadget", ".py", ".pyw", ".sh",
})
# Folders not worth searching (program files, caches, code dependencies)
# (Python environments are also skipped: they hold tens of thousands of library files)
_SKIP_DIRS = frozenset({"appdata", "node_modules", "venv", ".venv", "__pycache__", "$recycle.bin",
                        "site-packages", "dist-packages",
                        "windows", "program files", "program files (x86)", "programdata"})
# Windows "known folders", so Desktop/Documents moved into OneDrive are still found
_KNOWN_FOLDERS = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}
FOLDER_NAMES = tuple(_KNOWN_FOLDERS)


class PCHelperError(ValueError):
    """A request the PC helpers refuse or cannot do; the message is safe to show."""


# ---- status ------------------------------------------------------------------------------------
def _require_windows(feature: str) -> None:
    if sys.platform != "win32":
        raise PCHelperError(f"{feature} only works on Windows.")


def _gb(n: int) -> float:
    return round(n / 1024 ** 3, 1)


def battery_status() -> dict[str, Any]:
    _require_windows("Battery status")
    import ctypes
    from ctypes import wintypes

    class _PowerStatus(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

    status = _PowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return {"battery": "unknown"}
    if status.BatteryFlag == 128 or status.BatteryLifePercent == 255:
        return {"battery": "none (desktop PC, always on mains power)"}
    info: dict[str, Any] = {"battery_percent": status.BatteryLifePercent,
                            "plugged_in": status.ACLineStatus == 1,
                            "charging": bool(status.BatteryFlag & 8)}
    if status.ACLineStatus != 1 and status.BatteryLifeTime != 0xFFFFFFFF:
        hours, minutes = divmod(status.BatteryLifeTime // 60, 60)
        info["time_left"] = f"{hours} h {minutes} min"
    return info


def disk_status() -> list[dict[str, Any]]:
    _require_windows("Disk status")
    import ctypes

    drives = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        root = f"{chr(65 + i)}:\\"
        if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:  # 3 = fixed disk (skip USB, DVD, network)
            continue
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            continue
        drives.append({"drive": root[:2], "free_gb": _gb(usage.free), "total_gb": _gb(usage.total),
                       "used_percent": round(100 * usage.used / usage.total) if usage.total else 0})
    return drives


def memory_status() -> dict[str, Any]:
    _require_windows("Memory status")
    import ctypes
    from ctypes import wintypes

    class _MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    mem = _MemoryStatus()
    mem.dwLength = ctypes.sizeof(_MemoryStatus)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
    return {"memory_used_percent": mem.dwMemoryLoad, "memory_free_gb": _gb(mem.ullAvailPhys),
            "memory_total_gb": _gb(mem.ullTotalPhys)}


def pc_status() -> dict[str, Any]:
    _require_windows("PC status")
    import ctypes

    uptime_minutes = ctypes.windll.kernel32.GetTickCount64() // 60000
    days, rest = divmod(uptime_minutes, 1440)
    hours, minutes = divmod(rest, 60)
    return {**battery_status(), "disks": disk_status(), **memory_status(),
            "on_since": (dt.datetime.now() - dt.timedelta(minutes=uptime_minutes)).strftime("%a %d %b %H:%M"),
            "uptime": (f"{days} day{'s' if days > 1 else ''} " if days else "") + f"{hours} h {minutes} min"}


def format_status(status: dict[str, Any]) -> str:
    """Plain text for the /pc command."""
    lines = []
    if "battery_percent" in status:
        state = "charging" if status["charging"] else ("plugged in" if status["plugged_in"] else "on battery")
        extra = f", about {status['time_left']} left" if status.get("time_left") else ""
        lines.append(f"Battery: {status['battery_percent']}% ({state}{extra})")
    else:
        lines.append(f"Battery: {status.get('battery')}")
    for d in status["disks"]:
        lines.append(f"Disk {d['drive']} {d['free_gb']} GB free of {d['total_gb']} GB ({d['used_percent']}% used)")
    lines.append(f"Memory: {status['memory_used_percent']}% used, "
                 f"{status['memory_free_gb']} GB free of {status['memory_total_gb']} GB")
    lines.append(f"On since {status['on_since']} ({status['uptime']})")
    return "\n".join(lines)


# ---- folders and files -------------------------------------------------------------------------
def _known_folder(guid: str) -> Optional[Path]:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    raw = uuid.UUID(guid).bytes_le
    folder_id = _GUID.from_buffer_copy(raw)
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(out)) != 0:
        return None
    try:
        return Path(out.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def user_folders() -> dict[str, Path]:
    """Desktop, Documents, Downloads, Pictures, Music, Videos (where they really are)."""
    folders = {}
    for name, guid in _KNOWN_FOLDERS.items():
        path = _known_folder(guid) if sys.platform == "win32" else None
        path = path or Path.home() / name.capitalize()
        if path.is_dir():
            folders[name] = path
    return folders


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text.lower()) if len(w) > 1]


def find_files(query: str, roots: dict[str, Path], limit: int = MAX_FIND_RESULTS,
               max_seconds: float = MAX_FIND_SECONDS) -> dict[str, Any]:
    """Files and folders whose name contains every word of `query`, newest first."""
    words = _words(query)
    if not words:
        raise PCHelperError("Say what to look for, e.g. 'passport' or 'invoice march'.")
    deadline = time.monotonic() + max_seconds
    seen, hits, complete = 0, [], True
    for root in roots.values():
        stack = [root]
        while stack and complete:
            folder = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                seen += 1
                if seen > MAX_FIND_ENTRIES or time.monotonic() >= deadline:
                    complete = False
                    break
                name = entry.name
                if name.startswith((".", "~$")):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir and name.lower() in _SKIP_DIRS:
                    continue
                if all(w in name.lower() for w in words):
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    hits.append((info.st_mtime, entry.path, is_dir, info.st_size))
                if is_dir and not os.path.exists(os.path.join(entry.path, "pyvenv.cfg")):
                    stack.append(entry.path)
    hits.sort(reverse=True)
    results = [{"name": Path(p).name, "path": p, "type": "folder" if d else "file",
                "modified": dt.datetime.fromtimestamp(m).strftime("%d %b %Y"),
                **({} if d else {"size": _size(s)})}
               for m, p, d, s in hits[:limit]]
    out: dict[str, Any] = {"count": len(hits), "results": results,
                           "searched": ", ".join(n.capitalize() for n in roots)}
    if not complete:
        out["note"] = "The search stopped early (many files); there may be more matches."
    elif not hits:
        # Small models otherwise repeat the same search until the round limit
        out["note"] = (f"Nothing has '{query.strip()}' in its name. This is the final answer: tell the user "
                       "and suggest other words; do not search again with the same words.")
    return out


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if n < 1024:
            return f"{n} {unit}" if unit == "bytes" else f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def resolve_open_target(target: str, folders: dict[str, Path]) -> Path:
    """A folder name ('downloads') or a full path to an existing file or folder that is safe to open."""
    target = target.strip().strip('"')
    if target.lower() in folders:
        return folders[target.lower()]
    path = Path(os.path.expandvars(target)).expanduser()
    if not path.is_absolute():
        raise PCHelperError(f"Give the full path (use find_files first), or one of: {', '.join(folders)}.")
    if not path.exists():
        raise PCHelperError("That file or folder does not exist.")
    if path.is_file() and path.suffix.lower() in BLOCKED_EXTENSIONS:
        raise PCHelperError(f"Kris does not open {path.suffix} files: they are programs or scripts. "
                            "Open it yourself if you trust it.")
    return path


# ---- apps --------------------------------------------------------------------------------------
def _read_start_apps() -> list[dict[str, str]]:
    """Installed apps exactly as the Start menu lists them (name and Windows app id)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
        capture_output=True, timeout=30, creationflags=flags)
    data = json.loads(done.stdout.decode("utf-8", "replace") or "[]")
    data = [data] if isinstance(data, dict) else data
    return [{"name": a["Name"], "id": a["AppID"]} for a in data if a.get("Name") and a.get("AppID")]


class AppLauncher:
    def __init__(self, read_apps: Callable[[], list[dict[str, str]]] = _read_start_apps,
                 start: Callable[[str], None] = None) -> None:
        self._read_apps = read_apps
        self._start = start or getattr(os, "startfile", None)
        self._apps: list[dict[str, str]] = []
        self._read_at = 0.0
        self._lock = threading.Lock()

    def apps(self) -> list[dict[str, str]]:
        with self._lock:
            if not self._apps or time.monotonic() - self._read_at > APP_LIST_SECONDS:
                self._apps = [a for a in self._read_apps() if not a["name"].lower().startswith("uninstall")]
                self._read_at = time.monotonic()
            return self._apps

    def find(self, name: str) -> dict[str, str]:
        words = _words(name)
        if not words:
            raise PCHelperError("Say which app to open, e.g. 'calculator' or 'chrome'.")
        apps = self.apps()
        wanted = " ".join(words)
        exact = [a for a in apps if " ".join(_words(a["name"])) == wanted]
        matches = exact or [a for a in apps if all(w in a["name"].lower() for w in words)]
        if not matches and len(words) >= 2:
            # People say names loosely ("epic game store" for "Epic Games Launcher"): allow one missing word
            matches = [a for a in apps if sum(w in a["name"].lower() for w in words) >= len(words) - 1]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise PCHelperError(f"No installed app called '{name}' was found in the Start menu.")
        names = ", ".join(sorted(a["name"] for a in matches)[:10])
        raise PCHelperError(f"Several apps match '{name}': {names}. Ask the user which one.")

    def grounded_name(self, name: str, said: str) -> str:
        """The app the user actually named. Small models sometimes swap in another app
        (asked for the calculator, opened Excel), so the name must come from the user's words."""
        said_words = set(_words(said))
        if not said_words or set(_words(name)) & said_words:
            return name
        named = [a for a in self.apps() if set(_words(a["name"])) <= said_words]
        if len(named) == 1:
            return named[0]["name"]
        raise PCHelperError(f"The user did not ask for '{name}'. Open only the app the user named, "
                            "or ask which app they mean.")

    def open(self, name: str, said: str = "") -> str:
        if self._start is None:
            raise PCHelperError("Opening installed apps only works on Windows.")
        app = self.find(self.grounded_name(name, said))
        self._start(f"shell:AppsFolder\\{app['id']}")
        return app["name"]
