"""The browser window of the desktop app.

It is a Chromium-based browser in app mode, opened at once on a page that waits, since the
server takes seconds to start. Nothing of `ctx` is used here: while the window opens, the
server thread is still setting `ctx` up.

The page is a copy of `assets/pages/loading.html` in a folder of its own. A page opened from
a file can ask nothing of the app, but it can load a script from its folder. So the app
writes its messages there as `message-1.js`, `message-2.js` and so on: what it logs while
it starts, and at the end where to go, or that it could not start. The way back is `ChoiceServer` in
choices.py.
"""

from contextlib import suppress
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from typing import Any

from scraper import pick_chromium

from ..assets.pages import loading_page
from ..profiles import home
from ..recovery import Choice
from .choices import ChoiceServer
from .file_lock import FileLock

logger = logging.getLogger(__name__)

# If the browser process dies within this window after launch, the window never
# actually opened — fall back to the system browser instead.
LAUNCH_GRACE = 3.0

# How long the messages to the page are kept, once it was told where to go. The page reads
# them within a moment, and the address in the last one signs in.
FORGET_AFTER = 10.0

# How long the browser gets to close its window by itself.
QUIT_TIMEOUT = 5.0

# A folder of a page this old was left behind by a start that was killed. One in use is
# needed only until its server is up, and `wait_choice` keeps it young.
STALE_AFTER = 300.0


class FallbackException(Exception):
    """Raised when the app-mode window can't be used and we should fall back
    to opening the URL in the user's default browser."""


class AppWindow:
    def __init__(self, title: str) -> None:
        binary = pick_chromium()
        if not binary:
            raise FallbackException("No Chromium-based browser found")

        self._told = 0
        self._choices: ChoiceServer | None = None
        self._folder = self._make_folder()
        browser_data, self._lock = self._take_browser_data()
        page = self._folder / "index.html"
        shutil.copyfile(loading_page(), page)

        args = [
            str(binary),
            f"--app={page.as_uri()}",
            "--new-window",
            "--window-size=1400,1000",
            f"--user-data-dir={browser_data}",
            "--no-first-run",
            "--no-default-browser-check",
        ]

        logger.info(f"Opening app-mode browser: {binary}")
        self._proc = subprocess.Popen(args)
        self._opened = time.monotonic()
        self._exited: float | None = None
        logger.info(f"Started app (pid={self._proc.pid})")

        # The window is the browser's. On Windows the taskbar is told that it is this app's.
        self._closed = Event()
        if sys.platform == "win32":
            from .taskbar import adopt_windows

            Thread(
                daemon=True,
                name="taskbar",
                target=adopt_windows,
                args=(self._proc.pid, title, self._closed),
            ).start()

    @staticmethod
    def _take_browser_data() -> tuple[Path, FileLock]:
        """The first folder for the data of the browser that no other window has.

        A second browser on the same one hands its page over to the first, and ends.
        """
        number = 1
        while True:
            folder = home() / (f"app-browser-{number}" if number > 1 else "app-browser")
            lock = FileLock(folder / "app.lock")
            if lock.take():
                return folder, lock
            number += 1

    @staticmethod
    def _make_folder() -> Path:
        # Beside the browser's own data, which it can read for sure: a browser that is boxed
        # in, as a snap is, does not see the system's folder for temporary files.
        parent = home() / "tmp"
        parent.mkdir(parents=True, exist_ok=True)
        for old in parent.glob("window-*"):
            with suppress(OSError):
                if time.time() - old.stat().st_mtime > STALE_AFTER:
                    shutil.rmtree(old, ignore_errors=True)
        return Path(tempfile.mkdtemp(prefix="window-", dir=parent))

    # ------------------------------------------------------------------ #
    #                        Whether it is still open                     #
    # ------------------------------------------------------------------ #

    def _is_gone(self) -> bool:
        if self._proc.poll() is None:
            return False
        if self._exited is None:
            self._exited = time.monotonic()
        return True

    @property
    def pid(self) -> int:
        return self._proc.pid

    def never_opened(self) -> bool:
        """If the browser exits during the grace window, the window never opened."""
        return self._is_gone() and (self._exited or 0) - self._opened < LAUNCH_GRACE

    def closed_by_user(self) -> bool:
        return self._is_gone() and not self.never_opened()

    def confirm_opened(self) -> None:
        """Wait out the grace window. Raises FallbackException if the window never opened."""
        while time.monotonic() < self._opened + LAUNCH_GRACE:
            if self._is_gone():
                break
            time.sleep(0.1)
        if self.never_opened():
            raise FallbackException(f"Browser exited early (code={self._proc.poll()})")

    # ------------------------------------------------------------------ #
    #                          Telling the page                           #
    # ------------------------------------------------------------------ #

    def _tell(self, **message: Any) -> None:
        # Each message is a file of its own, numbered, and the page asks for them in order.
        # Written aside and then moved, so that the page never reads half of one.
        self._told += 1
        aside = self._folder / "message.tmp"
        aside.write_text(f"receive({json.dumps(message)});", encoding="utf-8")
        os.replace(aside, self._folder / f"message-{self._told}.js")

    def about(self, version: str) -> None:
        """Say which version of the app is starting."""
        with suppress(Exception):
            self._tell(version=version)

    def log(self, records: list[dict[str, Any]]) -> None:
        """Add to the log on the loading page. Each record has `time`, `level` and `text`."""
        if records:
            with suppress(Exception):
                self._tell(logs=records)

    def go(self, url: str) -> None:
        """Send the window from its loading page to *url*."""
        self._tell(go=url)

    def starting(self) -> None:
        """Show that the app starts, after the page showed something else."""
        with suppress(Exception):
            self._tell(start=True)

    def fail(self, reason: str, *, hint: str, report: bool, choices: list[Choice]) -> None:
        """Show on the loading page that the app could not start, and why. The log stays.

        With *report* the page asks to report it. `wait_choice` gives which one of the *choices*
        was taken.
        """
        with suppress(Exception):
            self._tell(
                fail={
                    "reason": reason,
                    "hint": hint,
                    "report": report,
                    "choices": [asdict(choice) for choice in choices],
                    "url": self._choice_url() if choices else "",
                }
            )

    def pick(self, folders: list[Path], choices: list[Choice]) -> None:
        """Show the profiles in *folders*, the last used first.

        `wait_choice` then gives `open-0` for the first one, `remove-0` to take it off the list,
        or the name of one of the *choices*.
        """
        self._tell(
            pick={
                "profiles": [{"name": x.name or str(x), "folder": str(x)} for x in folders],
                "choices": [asdict(choice) for choice in choices],
                "url": self._choice_url(),
            }
        )

    def note(self, text: str | None) -> None:
        """Answer a choice after which the page stays as it is, with *text* if there is one."""
        with suppress(Exception):
            self._tell(note=text)

    # ------------------------------------------------------------------ #
    #                        What the user chooses                        #
    # ------------------------------------------------------------------ #

    def _choice_url(self) -> str:
        if self._choices is None:
            self._choices = ChoiceServer()
        return self._choices.url

    def wait_choice(self) -> str | None:
        """Block until something is chosen on the page. None once the window is closed.

        The page takes no other choice until it is answered with one of the methods above.
        """
        while self._choices is not None and not self._is_gone():
            with suppress(OSError):
                os.utime(self._folder)
            choice = self._choices.take(timeout=0.2)
            if choice is not None:
                return choice
        return None

    # ------------------------------------------------------------------ #
    #                              The end                                #
    # ------------------------------------------------------------------ #

    def wait_closed(self) -> None:
        """Block until the window is closed."""
        with suppress(subprocess.TimeoutExpired):
            self._proc.wait(FORGET_AFTER)
        shutil.rmtree(self._folder, ignore_errors=True)
        self._proc.wait()
        self._lock.release()  # the app may be opened again while this one still ends

    def quit(self) -> None:
        """Close the window as its user would, from another thread than the one that waits.

        Killing the browser, as close does, can lose what the page has just saved, and the
        next window would offer to restore the last one.
        """
        if sys.platform == "win32":
            from .taskbar import close_windows

            close_windows(self._proc.pid)
        with suppress(subprocess.TimeoutExpired):
            self._proc.wait(QUIT_TIMEOUT)
            return
        self._proc.terminate()

    def close(self) -> None:
        self._closed.set()
        if self._choices is not None:
            self._choices.close()
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(2)
            except BaseException:
                self._proc.kill()
            logger.info(f"Closed app (pid={self._proc.pid}): {self._proc.poll()}")
        self._lock.release()
        shutil.rmtree(self._folder, ignore_errors=True)


def open_app_window(title: str) -> AppWindow | None:
    """Open the window on its loading page, or None where that cannot be done."""
    try:
        return AppWindow(title)
    except FallbackException as e:
        logger.info(f"App-mode window unavailable: {e}")
    except Exception:
        logger.exception("App window error")
    return None
