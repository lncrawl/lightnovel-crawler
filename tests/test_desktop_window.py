"""The window of the desktop app, without a browser."""

import os
import time
from types import SimpleNamespace

from lncrawl.desktop import window
from lncrawl.desktop.window import AppWindow


def test_a_second_start_leaves_a_page_that_waits_for_its_user(monkeypatch, tmp_path):
    monkeypatch.setattr(window, "home", lambda: tmp_path)
    killed, waiting = AppWindow._make_folder(), AppWindow._make_folder()
    long_ago = time.time() - window.STALE_AFTER - 60
    for folder in (killed, waiting):
        os.utime(folder, (long_ago, long_ago))

    first = object.__new__(AppWindow)
    first._folder, first._told = waiting, 0
    first._proc = SimpleNamespace(poll=lambda: None)  # type: ignore[assignment]
    first._choices = SimpleNamespace(take=lambda timeout: "open-0")  # type: ignore[assignment]
    assert first.wait_choice() == "open-0"

    AppWindow._make_folder()
    assert not killed.exists()
    first.go("http://localhost")
    assert (waiting / "message-1.js").is_file()
