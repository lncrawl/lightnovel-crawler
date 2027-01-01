"""What the desktop app tells its user outside of the window.

It prints to a console when there is one. On Windows a console that was made for the app is
hidden once the window is open, and brought back for an error. Where there is no console at
all, as in a macOS app bundle or `lncrawlw.exe`, a dialog is shown.
"""

from contextlib import suppress
import logging
import subprocess
import sys

logger = logging.getLogger(__name__)

APP_NAME = "Lightnovel Crawler"

_SPINNER = "|/-\\"


# ---------------------------------------------------------------------------
# Console output helpers
# ---------------------------------------------------------------------------


def line(message: str = "") -> None:
    print(message, flush=True)


def status(message: str) -> None:
    print(f"  {message}", flush=True)


def banner() -> None:
    bar = "=" * 52
    line()
    line(bar)
    line(f"  {APP_NAME}")
    line(bar)
    line()


def progress(message: str, frame: int) -> None:
    """Print *message* over the current line, with a spinner at its *frame*."""
    print(f"\r  {message} {_SPINNER[frame % len(_SPINNER)]} ", end="", flush=True)


def progress_done(message: str = "") -> None:
    """End the line of `progress`, with *message* in its place if there is one."""
    if message:
        print(f"\r  {message}".ljust(40), flush=True)
    else:
        line()


def fatal(message: str, error: BaseException, wait: bool = True) -> None:
    """Say that the app could not start, and with *wait* block until that was read."""
    restore_console()
    logger.error(message, exc_info=error)
    line()
    line("  " + "-" * 48)
    status(f"[ERROR] {message}")
    status(f"Reason: {error}")
    line("  " + "-" * 48)
    line()
    status("The application could not start. Review the messages above.")
    if not wait:
        return
    if no_console():
        dialog(f"{message}\n\n{error}", "Close")
        return
    with suppress(EOFError, KeyboardInterrupt):
        input("  Press Enter to close... ")


# ---------------------------------------------------------------------------
# Windows console show/hide
# ---------------------------------------------------------------------------

_console_hidden = False


def _console_hwnd():
    if sys.platform != "win32":
        return None
    import ctypes

    with suppress(Exception):
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        return hwnd or None
    return None


def owns_console() -> bool:
    """True when this process is the sole owner of its console window.

    An auto-created console (a frozen double-click launch) has exactly one
    attached process — us — so hiding it is safe. A console inherited from the
    user's terminal has more attached processes and must never be hidden."""
    if sys.platform != "win32":
        return False
    import ctypes

    with suppress(Exception):
        buffer = (ctypes.c_uint * 4)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(buffer, 4)
        return count == 1
    return False


def _terminal_hwnd(console: int):
    """The window of the terminal that shows *console*, or None when it shows itself.

    Under Windows Terminal the console window is a stand-in that is never on screen, so
    hiding it changes nothing. The terminal makes its own window the owner of that one.
    """
    import ctypes

    with suppress(Exception):
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        owner = user32.GetAncestor(console, 3)  # GA_ROOTOWNER
        if owner and owner != console:
            return owner
    return None


def _show_window(hwnd: int, command: int) -> None:
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow(hwnd, command)


def hide_console() -> None:
    global _console_hidden
    hwnd = _console_hwnd()
    if not hwnd:
        return
    with suppress(Exception):
        terminal = _terminal_hwnd(hwnd)
        if terminal:
            # Minimized and not hidden: the window can hold other tabs, which would be
            # out of reach until this app closes.
            _show_window(terminal, 6)  # SW_MINIMIZE
        else:
            _show_window(hwnd, 0)  # SW_HIDE
        _console_hidden = True


def restore_console() -> None:
    """Bring a previously hidden console back so the user can read errors."""
    global _console_hidden
    if not _console_hidden:
        return
    hwnd = _console_hwnd()
    if hwnd:
        import ctypes

        with suppress(Exception):
            terminal = _terminal_hwnd(hwnd)
            if terminal:
                _show_window(terminal, 9)  # SW_RESTORE
            else:
                _show_window(hwnd, 5)  # SW_SHOW
            ctypes.windll.user32.SetForegroundWindow(  # type: ignore[attr-defined]
                ctypes.c_void_p(terminal or hwnd)
            )
    _console_hidden = False


# ---------------------------------------------------------------------------
# Without a console: a macOS app bundle, and `lncrawlw.exe` on Windows
# ---------------------------------------------------------------------------


def no_console() -> bool:
    """True where nothing can be printed or typed, as in an app opened from the Finder."""
    if sys.platform == "win32":
        import ctypes

        with suppress(Exception):
            return not ctypes.windll.kernel32.GetConsoleWindow()
        return False
    if sys.platform != "darwin":
        return False
    with suppress(Exception):
        return not sys.stdin.isatty()
    return True


def dialog(message: str, button: str) -> bool:
    """Show a message and wait for its button. False if it could not be shown."""
    if sys.platform == "win32":
        import ctypes

        with suppress(Exception):
            # A message box has no button of our naming. 0x10000 brings it to the front.
            text = f"{message}\n\nPress OK to {button.lower()}."
            return bool(ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10000))
        return False
    script = (
        "display dialog (item 1 of argv) with title (item 2 of argv)"
        " buttons {item 3 of argv} default button 1"
    )
    with suppress(Exception):
        result = subprocess.run(
            ["osascript", "-e", "on run argv", "-e", script, "-e", "end run"]
            + [message, APP_NAME, button],
            capture_output=True,
            check=False,
        )
        return result.returncode == 0
    return False
