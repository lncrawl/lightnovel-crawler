import os
import platform
import subprocess
import sys
import time
from typing import TextIO

from .common import static_cached_property

# Arguments for `subprocess` that keep a console program from opening a console window of its
# own, which it does on Windows when the app runs without one.
NO_WINDOW: dict = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


class Platform:
    @static_cached_property
    @staticmethod
    def system():
        return platform.system()

    @static_cached_property
    @staticmethod
    def mac():
        return Platform.system == "Darwin"

    @static_cached_property
    @staticmethod
    def linux():
        return Platform.system == "Linux"

    @static_cached_property
    @staticmethod
    def posix():
        return sys.platform.startswith(("darwin", "cygwin", "linux"))

    @static_cached_property
    @staticmethod
    def windows():
        return Platform.system == "Windows"

    @static_cached_property
    @staticmethod
    def wsl():
        return "wsl" in platform.release().lower()

    @static_cached_property
    @staticmethod
    def ci():
        return "CI" in os.environ

    @static_cached_property
    @staticmethod
    def docker():
        if os.path.isfile("/.dockerenv"):
            return True
        path = "/proc/self/cgroup"
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                if "docker" in f.read():
                    return True
        return False


def system_env() -> dict[str, str]:
    """The environment for a program of the system.

    PyInstaller points some variables at the libraries of this program, which others cannot use.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            old = env.pop(f"{name}_ORIG", None)
            env.pop(name, None)
            if old:
                env[name] = old
    return env


def _pass_on_the_front() -> None:
    """Let another program come to the front, which Windows grants only to the one in use.

    An empty mouse event makes this process the one in use, and moves or clicks nothing.
    """
    if sys.platform != "win32":
        return
    import ctypes

    user32 = ctypes.windll.user32
    size = 40 if sys.maxsize > 2**32 else 28  # of an INPUT, and all zeros is an empty mouse event
    for _ in range(10):
        user32.SendInput(1, ctypes.create_string_buffer(size), size)
        if user32.AllowSetForegroundWindow(-1):  # ASFW_ANY
            return
        time.sleep(0.02)


def open_link(url: str) -> bool:
    """Open a web address in the default browser of this machine. False if that failed."""
    try:
        if sys.platform == "win32":
            _pass_on_the_front()
            os.startfile(url)
            return True
        program = subprocess.Popen(
            ["open" if sys.platform == "darwin" else "xdg-open", url],
            env=system_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return program.wait(2) == 0
    except subprocess.TimeoutExpired:
        return True  # xdg-open can run for as long as the browser does
    except OSError:
        return False


def is_terminal(stream: TextIO) -> bool:
    """Whether *stream* is a terminal. On Windows `isatty` is also true for `NUL`."""
    if sys.platform != "win32" or not stream.isatty():
        return stream.isatty()
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_ulong())))
