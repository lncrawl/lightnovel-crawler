"""Headers that tell a browser what a response must not be used for.

The web app keeps the login in the browser, so anything that gets a script to run
in its pages, or draws them inside another site, can act as the user.

- ``nosniff``: a file is what its type says. A browser left to guess can take a
  downloaded image or text file for a page and run what is in it.
- ``X-Frame-Options`` and ``frame-ancestors``: only this site may show these pages
  in a frame. Both are sent, as an old browser knows only the first.
- ``Referrer-Policy``: a site that a chapter links to, or loads a picture from, is
  not told the address of this server.

What a page of the web app may load is its own business, and it says so in its
``index.html``. A response that already carries one of these keeps its own.

The translator dashboard is the one thing made to be shown in a frame, and the web
app that frames it may be served from another address than this server (the dev
server, or a copy hosted apart), so it goes out without the two frame headers.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_ALWAYS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
)
_NO_FRAMING: tuple[tuple[str, str], ...] = (
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Content-Security-Policy", "frame-ancestors 'self'"),
)
_FRAMED_PREFIX = "/api/translator/"


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path") or "/"
        framed = path.startswith(_FRAMED_PREFIX) or path == _FRAMED_PREFIX[:-1]
        wanted = _ALWAYS if framed else _ALWAYS + _NO_FRAMING

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in wanted:
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
