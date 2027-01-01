"""The window of the desktop app, without a browser."""

import os
from threading import Thread
import time
from types import SimpleNamespace

import pytest

from lncrawl.context import ctx
from lncrawl.desktop import launcher, server, window
from lncrawl.desktop.file_lock import FileLock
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


def test_a_closed_app_lets_go_of_its_profile(tmp_path):
    local = server.LocalServer("localhost", 0)
    local._server = SimpleNamespace(should_exit=False)
    local._lock = FileLock(tmp_path / "app.lock")
    assert local._lock.take()

    def serve() -> None:
        while not local._server.should_exit:
            time.sleep(0.01)

    local._thread = Thread(target=serve, daemon=True)
    local._thread.start()
    assert not FileLock(tmp_path / "app.lock").take()
    local.stop()
    assert local.stopped
    assert FileLock(tmp_path / "app.lock").take()


def test_an_app_that_is_opened_again_at_once_waits_for_the_last_one_to_end():
    assert server.STOP_TIMEOUT + launcher.EXIT_TIMEOUT < server.CLOSING_TIMEOUT


@pytest.mark.parametrize("error", [None, KeyboardInterrupt])
def test_the_server_stops_before_the_installer_replaces_its_files(monkeypatch, error):
    done: list[str] = []

    def show(*args) -> None:
        done.append("closed")
        if error:
            raise error

    local = SimpleNamespace(url=lambda: "", stop=lambda: done.append("stopped"))
    monkeypatch.setattr(launcher, "open_app_window", lambda title: None)
    monkeypatch.setattr(launcher, "_start_server", lambda log: local)
    monkeypatch.setattr(launcher, "_wait_for_ready", lambda *args: None)
    monkeypatch.setattr(launcher, "_show", show)
    monkeypatch.setattr(launcher, "_force_exit", lambda: None)
    monkeypatch.setattr(ctx.updates, "run_installer", lambda: done.append("installer"))
    if error:
        with pytest.raises(error):
            launcher.start()
    else:
        launcher.start()
    assert done == ["closed", "stopped", "installer"]
