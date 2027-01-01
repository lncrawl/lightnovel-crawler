import select
import socket
import sys
import time


def free_port(host: str = "127.0.0.1", desired_port: int = 0) -> int:
    """
    Returns desired_port if it is free, otherwise returns a random free port.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            # Or a port that was just left counts as taken for a minute. Windows gives one in use.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, desired_port))
        except OSError:
            s.bind((host, 0))
        return s.getsockname()[1]


def localhost_address(port: int, wait: float = 3.0) -> str | None:
    """The address of `localhost` that takes a connection on *port*, if it has several.

    Windows needs two seconds to give up on an address where nothing listens, and `::1` is
    tried first. A database in Docker is published on `127.0.0.1` alone, so every new
    connection to `localhost` waited those two seconds, and a start opens two of them.
    All addresses are tried at once here, and the one that answers is used from then on.
    """
    try:
        found = socket.getaddrinfo("localhost", port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if len(found) < 2:
        return None

    opened: list[socket.socket] = []
    waiting: dict[socket.socket, str] = {}
    try:
        for family, kind, proto, _, address in found:
            try:
                sock = socket.socket(family, kind, proto)
            except OSError:
                continue
            opened.append(sock)
            sock.setblocking(False)
            sock.connect_ex(address)
            waiting[sock] = str(address[0])

        deadline = time.monotonic() + wait
        while waiting:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            pending = list(waiting)
            _, ready, failed = select.select([], pending, pending, left)
            for sock in ready:
                if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    return waiting[sock]
            for sock in (*ready, *failed):
                waiting.pop(sock, None)
        return None
    finally:
        for sock in opened:
            sock.close()
