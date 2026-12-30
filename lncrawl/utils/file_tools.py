from collections.abc import Iterator
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import shutil
import tempfile

from slugify import slugify

from .platforms import Platform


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
    name = slugify(
        name,
        max_length=255,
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
