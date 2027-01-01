"""Telling the user of the desktop app that a new version is out, and installing it.

Only the desktop app does this: `attach` is called once its window is shown, and until then,
as on a server, there is never an update.

On Windows the app fetches the installer, checks it against the digest that GitHub gives, and
closes its own window. The launcher starts the installer after that, since it replaces the files
the app runs from. Elsewhere the file of the release is only linked to.
"""

from collections.abc import Callable
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event, Lock, Thread
import time
from typing import Any

from ... import profiles
from ...assets.version import get_version
from ...context import ctx
from ...exceptions import AbortedException, ServerErrors
from ...server.models import AppUpdate

logger = logging.getLogger(__name__)

LATEST_RELEASE = "https://api.github.com/repos/lncrawl/lightnovel-crawler/releases/latest"
UPGRADE_COMMAND = "pip install -U lightnovel-crawler"

# How long an answer of GitHub is good for, and how soon to ask again after none. It takes 60
# requests an hour from an address, which other programs may need too.
_CHECK_AGAIN = 6 * 3600.0
_RETRY_AFTER = 600.0

# So that the page gets to show that the installer is opening
_CLOSE_DELAY = 1.0

_FOLDER = profiles.home() / "updates"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def _parse_version(text: str) -> tuple[int, ...] | None:
    match = _VERSION.fullmatch(text.strip())
    return tuple(int(x) for x in match.groups()) if match else None


def _asset_name() -> str | None:
    """The file of a release that this program came from. None where it came from pip."""
    if not getattr(sys, "frozen", False):
        return None
    if sys.platform == "win32":
        return "lncrawl.exe"
    if sys.platform == "darwin":
        in_bundle = ".app/Contents/" in Path(sys.executable).as_posix()
        return "lncrawl.dmg" if in_bundle else "lncrawl-mac"
    return "lncrawl-linux"


def download_url() -> str | None:
    """The file of the newest release for this program, whichever release that is.

    For a start that failed, when there is no `ctx` to ask GitHub with. None where the program
    came from pip.
    """
    name = _asset_name()
    if name is None:
        return None
    return f"https://github.com/lncrawl/lightnovel-crawler/releases/latest/download/{name}"


class UpdateService:
    def __init__(self) -> None:
        self._lock = Lock()
        self._check_lock = Lock()
        self._attached = False
        self._close_window: Callable[[], None] | None = None

        self._update: AppUpdate | None = None  # the newer release, if there is one
        self._digest = ""
        self._check_at = 0.0

        self._cancel = Event()
        self._installer: Path | None = None  # to start once the window is closed

    def attach(self, close_window: Callable[[], None] | None) -> None:
        """Say that this is the desktop app, and how to close its window if it has one."""
        self._close_window = close_window
        self._attached = True

    def cancel(self) -> None:
        """Stop the download, if one is running."""
        self._cancel.set()

    # ------------------------------------------------------------------ #
    #                         Whether there is one                        #
    # ------------------------------------------------------------------ #

    def info(self) -> AppUpdate | None:
        """The newer version and how far its download is, or None if there is nothing newer."""
        if not self._attached:
            return None
        with self._check_lock:
            if time.monotonic() >= self._check_at and not self._is_busy():
                self._check()
        with self._lock:
            if self._update is None:
                return None
            return self._update.model_copy(update={"running": ctx.scheduler.held})

    def _is_busy(self) -> bool:
        update = self._update
        return update is not None and update.state in ("downloading", "ready", "starting")

    def _check(self) -> None:
        import json

        try:
            release = json.loads(ctx.http.get(LATEST_RELEASE))
            update, digest = self._read(release)
        except Exception as e:
            # Nothing the user can do about it, and most often they are only offline
            logger.info(f"Could not look for a new version: {e!r}")
            self._check_at = time.monotonic() + _RETRY_AFTER
            return
        with self._lock:
            self._update, self._digest = update, digest
        self._check_at = time.monotonic() + _CHECK_AGAIN
        if update is None:
            shutil.rmtree(_FOLDER, ignore_errors=True)  # the installer that brought this version

    def _read(self, release: dict[str, Any]) -> tuple[AppUpdate | None, str]:
        """What to tell about *release*, and the digest of its installer."""
        tag = str(release["tag_name"])
        current, latest = _parse_version(get_version()), _parse_version(tag)
        if current is None or latest is None or latest <= current:
            return None, ""

        update = AppUpdate(
            current=get_version(),
            latest=tag.lstrip("v"),
            notes=release.get("body") or "",
            published_at=release.get("published_at"),
            url=release["html_url"],
        )
        name = _asset_name()
        if name is None:
            update.action = "command"
            return update, ""

        asset = next((x for x in release.get("assets", []) if x["name"] == name), None)
        if asset is None:
            return update, ""  # the page of the release is linked to instead
        update.url = asset["browser_download_url"]
        update.size = int(asset["size"])

        digest = _DIGEST.fullmatch(asset.get("digest") or "")
        if sys.platform == "win32" and self._close_window and digest:
            update.action = "install"
            return update, digest.group(1)
        return update, ""

    # ------------------------------------------------------------------ #
    #                            Installing it                            #
    # ------------------------------------------------------------------ #

    def install(self) -> AppUpdate | None:
        """Fetch the installer and start it, or only start it if it is here already.

        With requests running it is fetched and then waits for a second call, since starting it
        closes the app. A request that is cut short goes on when the app opens again.
        """
        self.info()
        with self._lock:
            update = self._update
            if update is None or update.action != "install":
                raise ServerErrors.not_found
            if update.state == "ready":
                self._start(update)
            elif update.state in ("idle", "failed"):
                self._cancel = Event()
                update.state, update.progress, update.error = "downloading", 0, None
                Thread(
                    daemon=True,
                    name="update",
                    target=self._fetch,
                    args=(update, self._digest, self._cancel),
                ).start()
        return self.info()

    def _fetch(self, update: AppUpdate, digest: str, signal: Event) -> None:
        file = _FOLDER / f"lncrawl-{update.latest}.exe"
        try:
            if not _is_intact(file, digest):
                self._download(update, file, digest, signal)
        except AbortedException:
            with self._lock:
                update.state = "idle"
            return
        except Exception as e:
            logger.warning(f"Could not download the new version: {e!r}")
            with self._lock:
                update.state, update.error = "failed", str(e) or type(e).__name__
            return

        is_free = ctx.scheduler.held == 0
        with self._lock:
            update.state, update.progress = "ready", 100
            if is_free:
                self._start(update)

    def _download(self, update: AppUpdate, file: Path, digest: str, signal: Event) -> None:
        import requests

        shutil.rmtree(_FOLDER, ignore_errors=True)
        _FOLDER.mkdir(parents=True, exist_ok=True)
        part = file.with_name(file.name + ".part")
        actual = hashlib.sha256()
        done = 0
        # Not with `ctx.http`, which does not say how far a download is.
        with requests.get(update.url, stream=True, timeout=(15, 60)) as resp:
            resp.raise_for_status()
            with part.open("wb") as out:
                for chunk in resp.iter_content(256 * 1024):
                    if signal.is_set():
                        raise AbortedException()
                    out.write(chunk)
                    actual.update(chunk)
                    done += len(chunk)
                    update.progress = min(99, done * 100 // max(1, update.size))
        if actual.hexdigest() != digest:
            part.unlink(missing_ok=True)
            raise ValueError("The downloaded file is damaged. Try again.")
        os.replace(part, file)

    def _start(self, update: AppUpdate) -> None:
        """Close the window, after which the launcher starts the installer. Holds the lock."""
        update.state = "starting"
        self._installer = _FOLDER / f"lncrawl-{update.latest}.exe"
        close = self._close_window

        def run() -> None:
            time.sleep(_CLOSE_DELAY)
            if close is not None:
                close()

        Thread(daemon=True, name="update-close", target=run).start()

    def run_installer(self) -> None:
        """Start the installer if the window was closed for it. The app has to exit right after."""
        installer = self._installer
        if sys.platform != "win32" or installer is None:
            return
        # The installer can open the app again, and what PyInstaller set for this one would
        # make the new one take itself for a part of it.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEI"))}
        logger.info(f"Starting the installer: {installer}")
        subprocess.Popen(
            [str(installer)],
            env=env,
            cwd=installer.parent,  # not the folder of the app, which it replaces
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )


def _is_intact(file: Path, digest: str) -> bool:
    try:
        with file.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == digest
    except OSError:
        return False
