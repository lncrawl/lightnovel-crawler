import socket
import sys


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
