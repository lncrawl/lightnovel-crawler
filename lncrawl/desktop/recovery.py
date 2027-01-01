"""What the user can do in the window before the app is open.

That is choosing a profile, when there are several, and going on after a start that failed. Each
function here waits for the choice. It says True when the app is to start with what is set now,
and False when the window was closed instead.
"""

from __future__ import annotations

import logging

from .. import profiles
from ..exceptions import (
    DatabaseTooNew,
    DatabaseUnreachable,
    ProfileProblem,
    SettingsProblem,
)
from ..recovery import ABOUT_CREATE, CREATE, PICK, RETRY, UPDATE, choices_after
from . import console
from .folder_dialog import pick_folder
from .window import AppWindow

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------ #
#                       After a start that failed                     #
# ------------------------------------------------------------------ #


def recover(window: AppWindow, error: Exception, can_start_again: bool) -> bool:
    choices = choices_after(error) if can_start_again else []
    window.fail(
        _reason_of(error),
        hint=ABOUT_CREATE if CREATE in choices else "",
        report=_is_fault(error),
        choices=choices,
    )
    if not choices:
        window.wait_closed()
        return False

    while True:
        choice = window.wait_choice()
        if choice is None:
            return False
        if choice == RETRY.name:
            return True
        if choice == PICK.name:
            return pick_profile(window)
        if choice == CREATE.name and _create_profile(window):
            return True
        if choice == UPDATE.name:
            _download_update(window)


def _reason_of(error: Exception) -> str:
    from ..services.system.updates import UPGRADE_COMMAND, download_url

    reason = str(error).strip() or type(error).__name__
    if isinstance(error, DatabaseTooNew) and not download_url():
        reason += f" Run this in a terminal: {UPGRADE_COMMAND}"
    return reason


def _is_fault(error: Exception) -> bool:
    """Whether *error* may be one of the app, and is worth a report."""
    known = (DatabaseTooNew, DatabaseUnreachable, ProfileProblem, SettingsProblem)
    return not isinstance(error, known)


def _download_update(window: AppWindow) -> None:
    import typer

    from ..services.system.updates import download_url

    typer.launch(download_url() or "")
    window.note(
        "The update is downloading in your browser. When it is done, close this window and open"
        " the file."
    )


# ------------------------------------------------------------------ #
#                               Profiles                              #
# ------------------------------------------------------------------ #


def pick_profile(window: AppWindow) -> bool:
    folders = profiles.listed()
    window.pick(folders, [CREATE])
    while True:
        choice = window.wait_choice()
        if choice is None:
            return False
        if choice == CREATE.name:
            if _create_profile(window):
                return True
            continue

        action, _, number = choice.partition("-")
        folder = folders[int(number)]
        try:
            if action == "remove":
                profiles.remove(folder)
                folders = profiles.listed()
                window.pick(folders, [CREATE])
            elif not profiles.is_there(folder):
                window.note(f"'{folder}' is not there. Is it on a drive that is not connected?")
            else:
                profiles.use(folder)
                return True
        except ProfileProblem as e:
            window.note(str(e))


def _create_profile(window: AppWindow) -> bool:
    """Ask for a folder and make it a profile. False if there is none in the end."""
    try:
        folder = pick_folder(f"{console.APP_NAME}: folder for the new profile", window.pid)
        if folder is None:
            window.note(None)
            return False
        profiles.add(folder)
        return True
    except (ProfileProblem, OSError) as e:
        logger.warning(f"No new profile: {e}")
        window.note(str(e))
        return False
