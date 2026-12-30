"""Make the windows of the browser that shows the app belong to the app on the Windows taskbar.

The window is Chrome's or Edge's, so the taskbar would file it under that browser: grouped with
its other windows, and pinned as a shortcut to the browser with an address that stops working
when the app closes. Windows reads the identity of a window from its property store, which
another process may write. With an identity and a command to start it again, the button stands
alone, and pinning it pins this app.
"""

from __future__ import annotations

from contextlib import suppress
import ctypes
import logging
from pathlib import Path
import sys
from threading import Event

logger = logging.getLogger(__name__)

# The same in `installer/installer.iss`, so that a pinned shortcut and the window are one button.
APP_USER_MODEL_ID = "LNCrawl.LightnovelCrawler"

# The icon of a pinned button where the program is Python's and has none of ours
_PACKAGED_ICON = str(Path(__file__).resolve().parent.parent / "assets" / "images" / "lncrawl.ico")

# Properties of System.AppUserModel
_RELAUNCH_COMMAND = 2
_RELAUNCH_ICON = 3
_RELAUNCH_NAME = 4
_ID = 5

_VT_LPWSTR = 31


class _GUID(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("data1", ctypes.c_ulong),
        ("data2", ctypes.c_ushort),
        ("data3", ctypes.c_ushort),
        ("data4", ctypes.c_ubyte * 8),
    ]


class _PropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]  # noqa: RUF012


class _PropVariant(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("vt", ctypes.c_ushort),
        ("reserved1", ctypes.c_ushort),
        ("reserved2", ctypes.c_ushort),
        ("reserved3", ctypes.c_ushort),
        ("pointer", ctypes.c_void_p),
        ("padding", ctypes.c_void_p),
    ]


def _guid(text: str) -> _GUID:
    value = _GUID()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))  # type: ignore[attr-defined]
    return value


def relaunch_command() -> tuple[str, str]:
    """The command that opens the app again, and where its icon is."""
    folder = Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False):
        program = folder / "lncrawlw.exe"
        if not program.is_file():
            program = Path(sys.executable).resolve()
        return f'"{program}"', f"{program},0"

    for program in (folder / "lncrawlw.exe", folder / "Scripts" / "lncrawlw.exe"):
        if program.is_file():
            return f'"{program}"', _PACKAGED_ICON
    pythonw = folder / "pythonw.exe"
    python = pythonw if pythonw.is_file() else Path(sys.executable)
    return f'"{python}" -m lncrawl app', _PACKAGED_ICON


def set_window_identity(hwnd: int, name: str) -> bool:
    """Give one window the identity of the app. False if Windows refused."""
    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
    shell32.SHGetPropertyStoreForWindow.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    store = ctypes.c_void_p()
    iid = _guid("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")  # IPropertyStore
    if shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store)) != 0:
        return False

    # IUnknown takes the first three places of the table, then GetCount, GetAt and GetValue.
    table = ctypes.cast(
        ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0],
        ctypes.POINTER(ctypes.c_void_p),
    )
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])  # type: ignore[attr-defined]
    set_value = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_PropertyKey),
        ctypes.POINTER(_PropVariant),
    )(table[6])
    commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(table[7])  # type: ignore[attr-defined]

    command, icon = relaunch_command()
    fmtid = _guid("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")
    # The identity goes last: the others are read when it is set.
    values = {
        _RELAUNCH_COMMAND: command,
        _RELAUNCH_NAME: name,
        _RELAUNCH_ICON: icon,
        _ID: APP_USER_MODEL_ID,
    }
    try:
        ok = True
        for pid, text in values.items():
            if not text:
                continue
            buffer = ctypes.create_unicode_buffer(text)
            key = _PropertyKey(fmtid, pid)
            value = _PropVariant(_VT_LPWSTR, 0, 0, 0, ctypes.cast(buffer, ctypes.c_void_p), None)
            ok = set_value(store, ctypes.byref(key), ctypes.byref(value)) == 0 and ok
        return commit(store) == 0 and ok
    finally:
        release(store)


def _windows_of(pid: int) -> list[int]:
    """The visible windows of a process that have no owner, which are the ones with a button."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.GetWindow.restype = ctypes.c_void_p
    user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
    def each(hwnd, _):
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if (
            owner_pid.value == pid
            and user32.IsWindowVisible(hwnd)
            and not user32.GetWindow(hwnd, 4)
        ):
            found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return found


def close_windows(pid: int) -> None:
    """Ask every window of process *pid* to close, as its close button does."""
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    for hwnd in _windows_of(pid):
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


def adopt_windows(pid: int, name: str, stop: Event) -> None:
    """Give every window that process *pid* opens the identity of the app, until *stop* is set.

    Run it in a thread of its own. It keeps looking, since the app can open more windows, and
    quickly at first, so that the button is not seen under the browser.
    """
    if sys.platform != "win32":
        return
    with suppress(Exception):
        ctypes.windll.ole32.CoInitialize(None)  # type: ignore[attr-defined]
    done: set[int] = set()
    started = 0
    while not stop.is_set():
        try:
            for hwnd in _windows_of(pid):
                if hwnd not in done and set_window_identity(hwnd, name):
                    done.add(hwnd)
                    logger.debug(f"Window {hwnd} is shown as {name!r} on the taskbar")
        except Exception:
            logger.debug("Could not set the taskbar identity", exc_info=True)
            return
        started += 1
        stop.wait(0.1 if started < 100 else 2)
