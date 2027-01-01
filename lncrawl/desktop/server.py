"""The server of the desktop app, which runs in a thread of the app's own process."""

import logging
import os
from threading import Thread
from typing import Any

from .. import profiles
from ..context import ctx
from ..enums import UserRole
from ..exceptions import ProfileProblem, StartProblem
from ..utils.sockets import free_port
from .file_lock import FileLock
from .logs import StartupLog

logger = logging.getLogger(__name__)

# How long an app whose window was just closed gets to end, when it is opened again at once.
CLOSING_TIMEOUT = 5.0

# How long the running requests get to stop, once the window is closed. With `EXIT_TIMEOUT` of the
# launcher it has to be less than the above, so that the app can be opened again at once.
STOP_TIMEOUT = 3.0


class LocalServer:
    def __init__(self, host: str, port: int, log: StartupLog | None = None) -> None:
        """*port* is the one it should have. It gets another when that is taken."""
        self.host = host
        self.port = port
        self._log = log
        self._lock: FileLock | None = None  # on the profile
        #: What ended the thread, if something did
        self.error: BaseException | None = None
        self._server: Any = None  # the `uvicorn.Server`, once it is made
        self._thread = Thread(daemon=True, name="server", target=self._run)

    def start(self) -> None:
        self._thread.start()

    @property
    def started(self) -> bool:
        """Whether the server answers.

        It is asked here and not over the network: on Windows a connection to a port that
        nothing listens on yet takes two seconds to fail. The server says so only after the
        lifespan's ctx.setup() completes, so `url` can be asked right after.
        """
        server = self._server
        return server is not None and bool(server.started)

    @property
    def stopped(self) -> bool:
        """Whether the thread has ended.

        uvicorn swallows a lifespan-startup failure and returns without raising, so the
        thread can end with no `error` set.
        """
        return not self._thread.is_alive()

    @property
    def can_start_again(self) -> bool:
        """Whether another server can be started in this process after this one failed.

        That is so while it was still setting `ctx` up. Later the app was changed for its port,
        and a thread that is only slow may be in the middle of a migration.
        """
        return self.error is not None and self._server is None

    def close(self) -> None:
        """Let go of what a start that failed still holds."""
        self._thread.join()
        ctx.destroy()  # nothing may hold a file of the database while its user looks into it
        if self._lock is not None:
            self._lock.release()

    def stop(self) -> None:
        """End the server and its background work, and let go of the profile.

        Without this the runners take one job after another for as long as Python waits for the
        threads of a crawl, and every new crawl fails.
        """
        if self._server is not None:
            self._server.should_exit = True  # and the lifespan calls `ctx.destroy`
        self._thread.join(STOP_TIMEOUT)
        if self._thread.is_alive():
            logger.warning(f"The server did not stop within {STOP_TIMEOUT:.0f}s")
        elif self._lock is not None:
            self._lock.release()

    def url(self) -> str:
        """The address of the app, with a token that signs the window in."""
        # It is on the command line of the browser and in its history, so it lasts only
        # as long as the window needs to open. The web app swaps it for a renewed one
        # with its first request, and goes on with that.
        token = ctx.users.generate_token(
            user=ctx.users.get_admin(),
            expiry_minutes=10,
            scopes=[UserRole.LOCAL],
        )
        return f"http://{self.host}:{self.port}/?authToken={token}"

    def _run(self) -> None:
        try:
            self._serve()
        except StartProblem as e:
            logger.error(e)  # its cause is in the log already
            self.error = e
        except BaseException as e:
            logger.exception("Server thread crashed")
            self.error = e

    def _serve(self) -> None:
        import uvicorn

        self._lock_profile()
        ctx.setup(log_level=2, wait_for_sync=False)

        from ..server.app import app
        from .middleware import OwnWindowOnly

        # Right before it is used, or another program can take it during the setup
        self.port = free_port(self.host, self.port)

        # The window signs in with the token of `url`, and is the only thing that should ask.
        # A page of another site, open in a browser on this machine, can reach the port too.
        ctx.users.refuse_default_password()
        app.add_middleware(OwnWindowOnly, port=self.port)

        # As `lncrawl server` runs it, but kept at hand: it says when it has started.
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                port=self.port,
                host=self.host,
                access_log=ctx.logger.is_debug,
                log_level=ctx.logger.level or "error",
                use_colors=os.getenv("NO_COLOR") != "1",
                timeout_graceful_shutdown=1,
            )
        )
        if self._log is not None:
            # Only now: making the config above has set uvicorn's loggers up anew. What
            # uvicorn says of a start that failed, such as a port in use, is nowhere else.
            self._log.listen_to("uvicorn")
        self._server.run()

    def _lock_profile(self) -> None:
        """Two apps with one profile would both run its requests."""
        folder = profiles.current()
        self._lock = FileLock(folder / "app.lock")
        if not self._lock.take(wait=CLOSING_TIMEOUT):
            raise ProfileProblem(
                f"The profile '{folder}' is open already. Go on in its window, or close that and"
                " try again after a moment."
            )
