#!/usr/bin/env python3

from contextlib import suppress
import os
import sys

# A program without a console, such as `lncrawlw.exe`, has no streams, and whatever prints or
# logs would raise. What is written goes nowhere there.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
if sys.stdin is None:
    sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115

# For encoding
with suppress(Exception):
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8")

# For executable bundles
is_frozen = bool(__package__ and getattr(sys, "frozen", False))
if is_frozen:
    path = os.path.realpath(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(os.path.dirname(path)))

    with suppress(Exception):
        import multiprocessing

        multiprocessing.freeze_support()

# Remove colors from terminal (Windows frozen builds and CI environments don't support ANSI)
if os.getenv("CI") or (is_frozen and sys.platform == "win32"):
    os.environ["TERM"] = "dumb"
    os.environ["NO_COLOR"] = "1"


def _is_windowed() -> bool:
    """Whether this is `lncrawlw`, the program that only opens the app, under any platform."""
    for path in (sys.executable, sys.argv[0] if sys.argv else ""):
        name = os.path.basename(path or "").lower()
        if os.path.splitext(name)[0] == "lncrawlw":
            return True
    return False


def gui():
    """Open the app in its own window. `lncrawlw` runs this, and takes no arguments."""
    from .server.desktop import start

    start(manage_console=True)


def main():
    if is_frozen and (len(sys.argv) <= 1 or _is_windowed()):
        # No CLI args: double-click launch — start the GUI. The program without a console
        # is only for that, as a command would have nowhere to print.
        gui()
    else:
        # Start main app
        from .app import app
        from .exceptions import StartProblem

        while True:
            try:
                app()
            except StartProblem as e:
                # The reason alone. What went wrong inside was logged where it happened.
                import logging

                from .commands.recovery import recover
                from .context import ctx

                logging.getLogger(__name__).error(e)
                if not recover(e):
                    sys.exit(1)
                ctx.forget()


if __name__ == "__main__":
    main()
