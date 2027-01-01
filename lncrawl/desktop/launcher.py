"""The start of the desktop app, step by step."""

from contextlib import suppress
import logging
import os
from threading import Event, Thread
import time

from .. import profiles
from ..assets.version import get_version
from ..context import ctx
from ..exceptions import StartProblem
from . import console
from .logs import StartupLog
from .recovery import pick_profile, recover
from .server import LocalServer
from .window import AppWindow, FallbackException, open_app_window

logger = logging.getLogger(__name__)

# How long we allow the server to finish first-run work (migrations, seeding,
# source loading) before giving up and showing the error to the user.
READY_TIMEOUT = 120.0

# How long Python gets to end the process, after the server was stopped.
EXIT_TIMEOUT = 1.0


class WindowClosed(Exception):
    """Raised when the window is closed before the server has started."""


def start(manage_console: bool = False) -> None:
    """Launch the desktop app.

    The window opens first, on a loading page, and goes to the app once the server
    is up. With several profiles it asks for one before that. The console stays visible during startup so any failure is readable; on a
    successful launch it is hidden (only when we own it — see `console.owns_console`).
    Pass manage_console=True from the frozen double-click path; leave it False
    when invoked from a real terminal (`lncrawl app`) so the user's shell is
    never hidden."""
    console.banner()

    log = StartupLog()
    window = open_app_window(console.APP_NAME)
    try:
        try:
            if window is not None:
                window.about(get_version())
            _choose_profile(window)
            while True:
                server = _start_server(log)
                try:
                    _wait_for_ready(server, window, log)
                    url = server.url()
                    break
                except WindowClosed:
                    raise
                except Exception as e:
                    if not _show_failure(server, window, log, e):
                        return
        except WindowClosed:
            console.status("The window was closed before the app was ready.")
            return
        finally:
            log.close()

        try:
            _show(window, url, manage_console)
        finally:
            _end(server)
    finally:
        if window is not None:
            window.close()


def _start_server(log: StartupLog) -> LocalServer:
    server = LocalServer("localhost", 31580, log)
    server.start()
    return server


def _wait_for_ready(server: LocalServer, window: AppWindow | None, log: StartupLog) -> None:
    """Block until the server has started, or raise with a clear reason.

    Meanwhile the window is told what the app logs."""
    deadline = time.monotonic() + READY_TIMEOUT
    frame = 0

    while time.monotonic() < deadline:
        console.progress("Starting the server", frame)
        frame += 1

        if window is not None:
            window.log(log.drain())

        # Surface a crashed server thread immediately instead of timing out.
        error = server.error
        if error is not None:
            console.progress_done()
            if isinstance(error, Exception):
                raise error
            # uvicorn leaves with `sys.exit` when it cannot start, as on a port in use.
            raise RuntimeError("The server stopped while it was starting.") from error

        if server.started:
            console.progress_done("Server is ready.")
            return

        # Fail fast instead of waiting for the full timeout.
        if server.stopped:
            console.progress_done()
            raise RuntimeError(
                "The server stopped before becoming ready; check the log for the cause."
            )

        if window is not None and window.closed_by_user():
            console.progress_done()
            raise WindowClosed()

        time.sleep(0.05)

    console.progress_done()
    raise TimeoutError(f"The server did not become ready within {int(READY_TIMEOUT)} seconds.")


def _choose_profile(window: AppWindow | None) -> None:
    """Let the user say which profile to open, when there are several."""
    try:
        if window is None or not profiles.must_ask():
            return
    except StartProblem:
        return  # the server fails with it too, and the window then shows it
    console.status("Choose a profile in the app window.")
    if not pick_profile(window) and not window.never_opened():
        raise WindowClosed()
    ctx.forget()
    window.starting()


def _show_failure(
    server: LocalServer, window: AppWindow | None, log: StartupLog, error: Exception
) -> bool:
    """Say that the app could not start, and block until that was read.

    True when the user chose something in the window after which it is to start again."""
    message = "The server failed to start."
    if window is None or window.never_opened() or window.closed_by_user():
        console.fatal(message, error)
        return False

    # The window has the reason and the log, and stays open for them. A dialog or a
    # prompt on top of it would close it as soon as it is answered.
    window.log(log.drain())
    console.fatal(message, error, wait=False)
    console.status("The app window shows the details. Close it to exit.")
    log.drain()  # what was printed just now, and the window says itself
    if server.can_start_again:
        server.close()
    if not recover(window, error, server.can_start_again):
        return False
    ctx.forget()
    window.starting()
    console.line()
    return True


def _show(window: AppWindow | None, url: str, manage_console: bool) -> None:
    """Show the app, and block until its user is done with it."""
    if window is not None and not window.never_opened():
        try:
            _show_in_window(window, url, manage_console)
            return
        except FallbackException as e:
            logger.info(f"App-mode window unavailable: {e}")
        except Exception:
            logger.exception("App window error")
            console.restore_console()
            console.status("Could not open the app window; using your default browser instead.")
    _show_in_system_browser(url)


def _end(server: LocalServer) -> None:
    """Stop what runs, so that the process ends and the app can be opened again."""
    server.stop()
    try:
        ctx.updates.run_installer()
    except OSError as e:
        logger.exception("Could not start the installer")
        console.dialog(f"The installer of the new version could not start.\n\n{e}", "Close")
    Thread(daemon=True, name="exit", target=_force_exit).start()


def _force_exit() -> None:
    """End the process though a thread still works. Its job goes on at the next start."""
    time.sleep(EXIT_TIMEOUT)
    os._exit(0)


def _show_in_window(window: AppWindow, url: str, manage_console: bool) -> None:
    """Send the window to the app, and block until it is closed."""
    ctx.updates.attach(window.quit)
    window.go(url)
    window.confirm_opened()

    console.line()
    console.status("The application is now open in a separate window.")
    if manage_console and console.owns_console():
        console.status("This console will hide. Closing the app window stops the server.")
        console.hide_console()
    else:
        console.status("Keep this window open. Closing it stops the server.")

    window.wait_closed()


def _show_in_system_browser(url: str) -> None:
    """Open the app in the default browser, and block until the user stops the server."""
    ctx.updates.attach(None)  # there is no window of ours to close for an installer
    console.restore_console()
    console.line()
    console.status("Opening in your default web browser:")
    console.line()
    console.line(f"    {url}")
    console.line()

    with suppress(Exception):
        import webbrowser

        webbrowser.open(url)

    if console.no_console():
        # `input` would end at once here and take the server with it.
        message = (
            f"{console.APP_NAME} is open in your web browser.\n\nIt runs until you stop it here."
        )
        if not console.dialog(message, "Stop"):
            with suppress(KeyboardInterrupt):
                Event().wait()
        return

    console.status("The server is running. Keep this window open to keep it running.")
    with suppress(EOFError, KeyboardInterrupt):
        input("  Press Enter to stop the server... ")
