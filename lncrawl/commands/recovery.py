"""What the user can do in a terminal after a start that failed, and the questions for a profile."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import questionary
import typer

from .. import profiles
from ..exceptions import DatabaseProblem, DatabaseTooNew, ProfileProblem, StartProblem
from ..recovery import ABOUT_CREATE, CREATE, PICK, RETRY, UPDATE, choices_after
from ..utils.platforms import is_terminal

_LEAVE = "leave"


def can_ask() -> bool:
    """Whether someone is there to answer. A script would wait for an answer forever."""
    if "--noin" in sys.argv or os.getenv("CI"):
        return False
    return is_terminal(sys.stdin) and is_terminal(sys.stdout)


def recover(error: StartProblem) -> bool:
    """Ask how to go on after *error*. True when the command is to run again."""
    if not can_ask():
        return False
    hint = _hint_after(error)
    if hint:
        typer.echo(hint)
    if not profiles.can_change():
        return False  # what is left is to try again, and that takes no question

    choices = choices_after(error)
    if CREATE in choices:
        typer.echo(ABOUT_CREATE)
    while True:
        choice = _select(
            "What do you want to do?",
            [
                *(questionary.Choice(x.label, value=x.name) for x in choices),
                questionary.Choice("Exit", value=_LEAVE),
            ],
        )
        if choice == RETRY.name:
            return True
        if choice == PICK.name and pick_profile():
            return True
        if choice == CREATE.name and create_profile():
            return True
        if choice == UPDATE.name:
            _download_update()
            return False
        if choice in (None, _LEAVE):
            return False


def pick_profile() -> bool:
    """Ask which profile to use. False if there is none in the end."""
    while True:
        folders = profiles.listed()
        choice = _select(
            "Which profile do you want to use?",
            [
                *(
                    questionary.Choice(
                        str(folder),
                        value=folder,
                        disabled=None if profiles.is_there(folder) else "not there",
                    )
                    for folder in folders
                ),
                questionary.Choice(CREATE.label, value=CREATE.name),
                questionary.Choice("Cancel", value=_LEAVE),
            ],
        )
        if isinstance(choice, Path):
            profiles.use(choice)
            say_current()
            return True
        if choice != CREATE.name:
            return False
        if create_profile():
            return True


def create_profile() -> bool:
    """Ask for a folder and make it a profile. False if there is none in the end."""
    from prompt_toolkit.completion import PathCompleter

    while True:
        # Not `questionary.path`: its Enter only closes the suggestions, which look like nothing
        answer = questionary.text(
            "Folder for the new profile (empty to cancel):",
            completer=PathCompleter(only_directories=True, expanduser=True),
            complete_while_typing=False,
        ).ask(kbi_msg="")
        # Windows copies a path with quotes around it
        folder = (answer or "").strip().strip('"')
        if not folder:
            return False
        try:
            profiles.add(Path(folder))
        except ProfileProblem as e:
            typer.secho(str(e), fg="yellow")
            continue
        say_current()
        return True


def say_current() -> None:
    typer.echo(f"The app and its commands now use '{profiles.listed()[0]}'.")


def _select(message: str, choices: list[questionary.Choice]) -> str | Path | None:
    return questionary.select(message, choices=choices).ask(kbi_msg="")


def _hint_after(error: StartProblem) -> str:
    """The command that helps against *error*, if there is one."""
    from ..services.system.updates import UPGRADE_COMMAND, download_url

    if isinstance(error, DatabaseTooNew):
        return "" if download_url() else f"To update it: {UPGRADE_COMMAND}"
    if isinstance(error, DatabaseProblem):
        return "To use another database: lncrawl config set database url"
    return ""


def _download_update() -> None:
    from ..services.system.updates import download_url

    url = download_url() or ""
    typer.launch(url)
    typer.echo(f"The update is downloading in your browser. If it is not, open {url}")
