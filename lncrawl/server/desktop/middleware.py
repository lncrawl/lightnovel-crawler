"""Keeps the server of the desktop app to the window that the app opens.

The desktop app is a server on a port of the machine, and a browser lets a page of any site
send a request to such a port. So the app answers only its own pages:

- ``Host`` is the name the browser asked for. It has to be `localhost` or a loopback address,
  on the port of the app. A site can give its own name the address of this machine, and its
  page would then pass for one of the app's, but that name is not `localhost`.
- ``Origin`` is the site of the page that asks, and a browser sends it with every request
  that another site can make count. If it is there, it has to be the app's too. A program
  that is no browser sends none.

`lncrawl server` does not use this: its pages may be opened from anywhere.
"""

from ipaddress import ip_address
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from ...exceptions import ServerErrors


class OwnWindowOnly:
    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        self.port = port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._is_own(Headers(scope=scope)):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await ServerErrors.forbidden.to_response()(scope, receive, send)

    def _is_own(self, headers: Headers) -> bool:
        if not self._is_here(f"//{headers.get('host', '')}"):
            return False
        origin = headers.get("origin")
        return origin is None or self._is_here(origin)

    def _is_here(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
            if parts.port != self.port:
                return False
            host = parts.hostname or ""
            return host == "localhost" or ip_address(host).is_loopback
        except ValueError:
            return False  # such as `Origin: null`, or a port that is no number
