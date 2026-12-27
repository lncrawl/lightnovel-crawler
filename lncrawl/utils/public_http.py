"""Fetching an address somebody else chose, without letting it reach this network.

For a URL that comes from outside, such as the site a favicon is asked for. Checking the name
before the request is not enough: the name can resolve to something else a moment later, and a
reply can redirect. So the check is made on the connection itself, on every hop, before anything
is sent over it.
"""

import ipaddress
import socket
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

MAX_REDIRECTS = 3
CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 10.0


class NotPublic(OSError):
    """The address is on this machine or its network."""


def _require_public_peer(sock: socket.socket) -> None:
    peer = str(sock.getpeername()[0]).split("%")[0]
    ip = ipaddress.ip_address(peer)
    if not (getattr(ip, "ipv4_mapped", None) or ip).is_global:
        sock.close()
        raise NotPublic(f"{peer} is not a public address")


class _PublicHTTPConnection(HTTPConnection):
    def _new_conn(self) -> socket.socket:
        sock = super()._new_conn()
        _require_public_peer(sock)
        return sock


class _PublicHTTPSConnection(HTTPSConnection):
    # Called before the TLS handshake, so nothing is sent to a refused address.
    def _new_conn(self) -> socket.socket:
        sock = super()._new_conn()
        _require_public_peer(sock)
        return sock


class _PublicHTTPPool(HTTPConnectionPool):
    ConnectionCls = _PublicHTTPConnection  # pyright: ignore[reportAssignmentType]


class _PublicHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _PublicHTTPSConnection  # pyright: ignore[reportAssignmentType]


class _PublicAdapter(HTTPAdapter):
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _PublicHTTPPool,
            "https": _PublicHTTPSPool,
        }


def fetch_public(url: str, *, max_bytes: int) -> bytes:
    """The body of *url*, from the public internet only, and at most *max_bytes* of it.

    Raises `requests.RequestException` when the address or a redirect leads anywhere else, when
    the reply is an error, and when the body is larger than *max_bytes*.
    """
    with requests.Session() as session:
        # Only these two schemes have an adapter, so a redirect to any other is refused.
        session.adapters.clear()
        session.mount("http://", _PublicAdapter(max_retries=0))
        session.mount("https://", _PublicAdapter(max_retries=0))
        # A proxy from the environment would be the peer, and would pass for whatever is behind it.
        session.trust_env = False
        session.max_redirects = MAX_REDIRECTS

        deadline = time.monotonic() + CONNECT_TIMEOUT + READ_TIMEOUT
        with session.get(url, stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)) as resp:
            resp.raise_for_status()
            body = bytearray()
            for chunk in resp.iter_content(chunk_size=16 * 1024):
                body += chunk
                if len(body) > max_bytes:
                    raise requests.RequestException(f"more than {max_bytes} bytes")
                if time.monotonic() > deadline:
                    raise requests.Timeout("the body took too long")
            return bytes(body)
