"""The dialog of the system to choose a folder with."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Thread


def pick_folder(title: str, owner_pid: int | None = None) -> Path | None:
    """Ask for a folder, and wait for it. None when the user cancels.

    On Windows the dialog is on top of the window of process *owner_pid*. Raises `OSError` where
    no dialog can be shown.
    """
    if sys.platform == "win32":
        return _on_windows(title, owner_pid)
    if sys.platform == "darwin":
        script = "POSIX path of (choose folder with prompt (item 1 of argv))"
        return _run(["osascript", "-e", "on run argv", "-e", script, "-e", "end run", title])
    if shutil.which("zenity"):
        return _run(["zenity", "--file-selection", "--directory", f"--title={title}"])
    if shutil.which("kdialog"):
        return _run(["kdialog", "--title", title, "--getexistingdirectory", str(Path.home())])
    raise OSError("This system has no dialog for a folder: neither zenity nor kdialog is there.")


def _run(command: list[str]) -> Path | None:
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        # PyInstaller points these at the libraries of this program, which others cannot use
        for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            old = env.pop(f"{name}_ORIG", None)
            env.pop(name, None)
            if old:
                env[name] = old
    result = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    chosen = result.stdout.strip()
    if result.returncode == 0 and chosen:
        return Path(chosen)
    if result.returncode in (0, 1):
        return None  # cancelled
    raise OSError(result.stderr.strip() or f"{command[0]} failed")


def _on_windows(title: str, owner_pid: int | None) -> Path | None:
    from .taskbar import _windows_of

    owners = _windows_of(owner_pid) if owner_pid else []
    done: list[Path | None] = []
    failed: list[OSError] = []

    def run() -> None:
        try:
            done.append(_show_dialog(title, owners[0] if owners else None))
        except OSError as e:
            failed.append(e)

    # In a thread of its own, as the dialog wants one that COM was set up for in its way
    thread = Thread(name="folder-dialog", target=run)
    thread.start()
    thread.join()
    if failed:
        raise failed[0]
    return done[0] if done else None


# Places in the tables of IFileOpenDialog and IShellItem, see shobjidl_core.h
_RELEASE = 2
_SHOW = 3
_SET_OPTIONS = 9
_SET_TITLE = 17
_GET_RESULT = 20
_GET_DISPLAY_NAME = 5

_FOLDERS_ONLY = 0x20 | 0x40  # FOS_PICKFOLDERS and FOS_FORCEFILESYSTEM
_FILE_PATH = 0x80058000  # SIGDN_FILESYSPATH
_CANCELLED = 0x800704C7


def _show_dialog(title: str, owner: int | None) -> Path | None:
    from .taskbar import _guid

    ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]

    def call(item: ctypes.c_void_p, place: int, kinds: list, *args) -> int:
        table = ctypes.cast(
            ctypes.cast(item, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)(table[place])  # type: ignore[attr-defined]
        return method(item, *args) & 0xFFFFFFFF

    def check(code: int) -> None:
        if code:
            raise OSError(f"The dialog for a folder failed with 0x{code:08X}")

    ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    dialog, item, name = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_wchar_p()
    try:
        check(
            ole32.CoCreateInstance(
                ctypes.byref(_guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")),  # FileOpenDialog
                None,
                1,  # CLSCTX_INPROC_SERVER
                ctypes.byref(_guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")),  # IFileOpenDialog
                ctypes.byref(dialog),
            )
            & 0xFFFFFFFF
        )
        check(call(dialog, _SET_OPTIONS, [ctypes.c_uint], _FOLDERS_ONLY))
        check(call(dialog, _SET_TITLE, [ctypes.c_wchar_p], title))
        code = call(dialog, _SHOW, [ctypes.c_void_p], owner)
        if code == _CANCELLED:
            return None
        check(code)
        check(call(dialog, _GET_RESULT, [ctypes.c_void_p], ctypes.byref(item)))
        kinds = [ctypes.c_uint, ctypes.c_void_p]
        check(call(item, _GET_DISPLAY_NAME, kinds, _FILE_PATH, ctypes.byref(name)))
        return Path(name.value) if name.value else None
    finally:
        if name:
            ole32.CoTaskMemFree(name)
        for thing in (item, dialog):
            if thing:
                call(thing, _RELEASE, [])
        ole32.CoUninitialize()
