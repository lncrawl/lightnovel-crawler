"""How the page that the window opens on tells the app what its user chose."""

from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Queue
import secrets
from threading import Thread


@dataclass(frozen=True)
class Choice:
    """A button on the page."""

    name: str
    label: str


class ChoiceServer:
    """Takes the choices of the page.

    That page was opened from a file, so it can neither ask the app something nor read an
    answer. But it can go to an address, and a page stays where it is when the answer to that
    is "204 No Content". The address has a secret in it, since any page that is open in a
    browser on this machine can reach the port too.
    """

    def __init__(self) -> None:
        self._chosen: Queue[str] = Queue()
        prefix = f"/{secrets.token_urlsafe(24)}/"
        chosen = self._chosen

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                known = self.path.startswith(prefix)
                self.send_response(204 if known else 404)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if known:
                    chosen.put(self.path.removeprefix(prefix))

            def log_message(self, format: str, *args: object) -> None:
                pass  # it would print the address

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}{prefix}"
        Thread(daemon=True, name="choices", target=self._server.serve_forever).start()

    def take(self, timeout: float) -> str | None:
        """The next choice, or None if there is none within *timeout* seconds."""
        try:
            return self._chosen.get(timeout=timeout)
        except Empty:
            return None

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
