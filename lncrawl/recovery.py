"""What helps after a start that failed.

The window of the desktop app (`server/desktop/recovery.py`) and a terminal
(`commands/recovery.py`) offer the same, each in its own way.
"""

from contextlib import suppress
from dataclasses import dataclass

from . import profiles
from .exceptions import DatabaseTooNew, ProfileProblem, StartProblem


@dataclass(frozen=True)
class Choice:
    """A button in the window, or a line to select in a terminal."""

    name: str
    label: str


UPDATE = Choice("update", "Download the update")
RETRY = Choice("retry", "Try again")
CREATE = Choice("create", "Create a new profile")
PICK = Choice("pick", "Choose another profile")

ABOUT_CREATE = "A new profile is an empty library in a folder of its own. This one is not changed."


def choices_after(error: Exception) -> list[Choice]:
    """What helps against *error*, the best one first."""
    from .services.updates import download_url

    choices = [RETRY]
    if isinstance(error, DatabaseTooNew) and download_url():
        choices.insert(0, UPDATE)
    if isinstance(error, StartProblem) and profiles.can_change():
        # Unless the list of them is what cannot be read
        with suppress(ProfileProblem):
            choices.append(PICK if profiles.must_ask() else CREATE)
    return choices
