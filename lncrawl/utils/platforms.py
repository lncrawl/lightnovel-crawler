import os
import platform
import sys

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
