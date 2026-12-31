from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import TypeVar

from .platforms import Platform

T = TypeVar("T")


@contextmanager
def atomic_write(path: str | Path, mode: str = "wb") -> Iterator:
    """Atomically write to `path` via a sibling temp file in the same directory.

    On context exit the temp file is renamed onto the target with `os.replace`,
    which is atomic on POSIX and Windows. On exception the temp file is removed
    and the original (if any) is left untouched.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        with os.fdopen(fd, mode) as f:
            yield f
        os.replace(tmp_name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise


def when_free(use: Callable[[], T]) -> T:
    """Run *use* on a file, again for a second while Windows refuses it.

    It does for a moment when another command, started at the same time, has the file open.
    """
    for wait in (0.01, 0.02, 0.04, 0.08, 0.15, 0.3, 0.4):
        try:
            return use()
        except PermissionError:
            time.sleep(wait)
    return use()


def write_if_changed(file: Path, text: str) -> None:
    """Make *text* the content of *file*, for commands that may do so at the same time.

    A file that holds it already is left alone, so it can be read-only then.
    """
    if file.is_file() and text == when_free(
        lambda: file.read_text(encoding="utf-8", errors="replace")
    ):
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    # Not `atomic_write`, whose file only the user who runs the app can read
    tmp = file.with_name(f"{file.name}.tmp{os.getpid()}-{threading.get_ident()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        when_free(lambda: os.replace(tmp, file))
    except OSError:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def link_or_copy(source: Path, target: Path) -> None:
    """Make `target` another name of the file `source`, which takes no space of its own.

    It becomes a copy where the disk has no hard links, such as exFAT and some network drives.
    A `target` that is there already is left alone.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except FileExistsError:
        return
    except OSError:
        with source.open("rb") as src, atomic_write(target) as dst:
            shutil.copyfileobj(src, dst)


def format_size(num_bytes: int, decimals: int = 1, suffix: str = "B") -> str:
    """
    Convert a size in bytes into a human-readable string representing the size,
    e.g. "117.7 MB" or "9.0 GB".

    Units go up to zettabytes (ZB), then yottabytes (YB) as a fallback.
    """
    units = ["", "K", "M", "G", "T", "P", "E", "Z"]
    size = float(num_bytes)
    for unit in units:
        if abs(size) < 1024.0:
            return f"{size:.{decimals}f} {unit}{suffix}"
        size /= 1024.0
    return f"{size:.{decimals}f} Y{suffix}"


# Windows reserved device names
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str) -> str:
    """*name* as part of a file name, short enough to add a volume, a language and a suffix."""
    # Not at the top, as every command loads this module for its settings
    from slugify import slugify

    name = slugify(
        name,
        max_length=120,
        separator=" ",
        # Windows forbidden: < > : " / \ | ? *
        # URL reserved/special: # % & ; = @ ^ ` { } !
        # Control chars: \x00-\x1F (C0) and \x7F (DEL)
        regex_pattern=r'[<>:"/\\|?*#%&+;=@^`{}!\x00-\x1F\x7F]',
    )
    # A removed character leaves a space beside the ones around it: "Re: Zero" has two by now.
    name = " ".join(name.split()).strip(" .").strip("-") or "untitled"
    if name.upper() in _WINDOWS_RESERVED:
        name = f"_{name}"
    return name or "untitled"


def open_folder(folder_path: str | Path) -> None:
    if Platform.windows:
        os.system(f'explorer.exe "{folder_path}"')
    elif Platform.wsl:
        os.system(f'cd "{folder_path}" && explorer.exe .')
    elif Platform.linux:
        os.system(f'xdg-open "{folder_path}"')
    elif Platform.mac:
        os.system(f'open "{folder_path}"')
