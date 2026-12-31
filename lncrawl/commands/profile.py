from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer

from .. import profiles
from ..exceptions import ProfileProblem

app = typer.Typer(
    help="Keep several libraries, each in a folder of its own.",
    no_args_is_help=True,
)


@contextmanager
def _reasons() -> Iterator[None]:
    """End the command with the reason alone when a profile cannot be used."""
    try:
        if not profiles.can_change():
            raise ProfileProblem(
                "There are no profiles while LNCRAWL_DATA_PATH, LNCRAWL_CONFIG or --config is set."
            )
        yield
    except ProfileProblem as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from e


@app.command("list", help="List the profiles. The one in use has a star.")
def list_profiles():
    with _reasons():
        for index, folder in enumerate(profiles.listed()):
            missing = "" if profiles.is_there(folder) else "  (not there)"
            typer.echo(f"{' ' if index else '*'} {folder}{missing}")


@app.command("use", help="Switch to another profile.")
def use_profile(
    folder: Path | None = typer.Argument(None, help="Folder of the profile. Asks without it."),
):
    from .recovery import can_ask, pick_profile, say_current

    with _reasons():
        if folder is None:
            if not can_ask():
                raise ProfileProblem("Name the folder of the profile.")
            if not pick_profile():
                raise typer.Exit(1)
            return
        folder = profiles.full_path(folder)
        if folder not in profiles.listed():
            raise ProfileProblem(
                f"'{folder}' is not on the list. To put it there: lncrawl profile add"
            )
        if not profiles.is_there(folder):
            raise ProfileProblem(
                f"'{folder}' is not there. Is it on a drive that is not connected?"
            )
        profiles.use(folder)
        say_current()


@app.command("add", help="Create a profile in an empty folder, or add one, and switch to it.")
def add_profile(
    folder: Path = typer.Argument(..., help="An empty folder, or one that holds a profile."),
):
    from .recovery import say_current

    with _reasons():
        profiles.add(folder)
        say_current()


@app.command("remove", help="Take a profile off the list. Its files stay.")
def remove_profile(
    folder: Path = typer.Argument(..., help="Folder of the profile."),
):
    from .recovery import say_current

    with _reasons():
        folder = profiles.full_path(folder)
        folders = profiles.listed()
        if folder not in folders:
            raise ProfileProblem(f"'{folder}' is not on the list.")
        if len(folders) == 1:
            raise ProfileProblem(f"'{folder}' is the only profile.")
        profiles.remove(folder)
        kept = " Its files are still there." if folder.is_dir() else ""
        typer.echo(f"'{folder}' is off the list.{kept}")
        if folder == folders[0]:
            say_current()
