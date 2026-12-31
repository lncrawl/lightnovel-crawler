"""The folder that the app keeps its data in.

Such a folder is a profile: the settings, the database, the files of the novels, all of it. The
first profile is the standard folder of the system. `lncrawl profile` and the desktop app can make
others, and `profiles.txt` in the standard folder names them, one path on a line and the last used
first. That is no setting, as the settings are in the profile themselves.

`LNCRAWL_DATA_PATH` goes before the list, and so does a settings file that a command names.
"""

import os
from pathlib import Path

import typer

# Read once. A `.env` is loaded later, and has never moved the data.
_FIXED = os.getenv("LNCRAWL_DATA_PATH")

# What a system puts into a folder by itself
_NOT_FILES = frozenset({"desktop.ini", "thumbs.db", ".ds_store", ".directory"})

_current: Path | None = None


def home() -> Path:
    """The standard folder. It also holds what is not of a profile, such as the browser window."""
    return Path(_FIXED or typer.get_app_dir("LNCrawl", force_posix=True, roaming=True)).absolute()


def list_file() -> Path:
    return home() / "profiles.txt"


def can_change() -> bool:
    return not (_FIXED or os.getenv("LNCRAWL_CONFIG"))


def listed() -> list[Path]:
    """The profiles that are known, the last used first. There is always one."""
    if not can_change() or not list_file().is_file():
        return [home()]
    try:
        lines = list_file().read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError) as e:
        raise _problem(f"The list of profiles '{list_file()}' cannot be read: {e}.") from e
    folders = [Path(line.strip()) for line in lines if line.strip()]
    return list(dict.fromkeys(x for x in folders if x.is_absolute())) or [home()]


def is_there(folder: Path) -> bool:
    """Whether *folder* can be opened. The standard one is made when it is missing."""
    return folder == home() or folder.is_dir()


def full_path(folder: Path) -> Path:
    """*folder* as the list has it, whichever way it was typed."""
    return Path(os.path.abspath(folder.expanduser()))


def must_ask() -> bool:
    """Whether the user has to say which one to open."""
    folders = listed()
    return len(folders) > 1 or not is_there(folders[0])


def current() -> Path:
    """The folder of this run. A change of the list by another program does not move it."""
    global _current
    if _current is None:
        folder = listed()[0]
        if not is_there(folder):
            # Making it anew would look as if the library was gone
            raise _problem(
                f"The folder of the profile '{folder}' is not there. Choose another one in the"
                " desktop app, or with: lncrawl profile use"
            )
        _current = folder
    return _current


def use(folder: Path) -> None:
    """Open *folder* in this run, and in the next ones."""
    global _current
    folders = listed()
    if folder in folders:
        folder = folders.pop(folders.index(folder))  # Windows takes it in small letters too
    _save([folder, *folders])
    _current = folder


def add(folder: Path) -> None:
    """Make *folder* a profile, or take the one that it holds, and use it."""
    folder = full_path(folder)
    settings = folder / "config.json"
    if folder not in listed() and not settings.is_file():
        if any(folder.is_relative_to(x) for x in listed()):
            raise _problem(f"'{folder}' is inside another profile. Choose a folder elsewhere.")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if any(x.name.lower() not in _NOT_FILES for x in folder.iterdir()):
                raise _problem(
                    f"'{folder}' is not empty. Choose an empty folder, or one that holds a profile."
                )
            # Named here, or `DATABASE_URL` would lead to the database of the other profile
            url = f"sqlite:///{(folder / 'sqlite.db').as_posix()}"
            _write(settings, _as_json({"database": {"url": url}}))
        except OSError as e:
            raise _problem(f"'{folder}' cannot be used: {e.strerror or e}.") from e
    use(folder)


def remove(folder: Path) -> None:
    """Take *folder* off the list. Its files stay."""
    _save([x for x in listed() if x != folder])


def _save(folders: list[Path]) -> None:
    if not can_change() or folders == listed():
        return
    try:
        list_file().parent.mkdir(parents=True, exist_ok=True)
        _write(list_file(), "".join(f"{folder}\n" for folder in folders))
    except OSError as e:
        raise _problem(f"'{list_file()}' cannot be written: {e.strerror or e}.") from e


def _write(file: Path, text: str) -> None:
    aside = file.with_name(f"{file.name}.tmp")
    aside.write_text(text, encoding="utf-8")
    os.replace(aside, file)


def _as_json(value: dict) -> str:
    import json

    return json.dumps(value, indent=2, ensure_ascii=False)


def _problem(text: str) -> Exception:
    from .exceptions import ProfileProblem

    return ProfileProblem(text)
