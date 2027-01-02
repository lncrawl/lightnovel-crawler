"""The test of a proxy in the settings."""

from types import SimpleNamespace

from scraper import Scraper

from lncrawl.context import ctx
from lncrawl.utils.proxy_tools import ProxyExit


def test_a_proxy_is_tested_with_the_password_that_was_saved(monkeypatch):
    saved = ProxyExit(url="http://me:secret@127.0.0.1:1")
    monkeypatch.setattr(type(ctx.config.proxy), "proxies", [saved])
    used = []

    def no_answer(self, url, **kwargs):
        used.extend(spec.url for spec in self.config.exits)
        raise ValueError(f"bad proxy {saved.url}")

    monkeypatch.setattr(Scraper, "get", no_answer)
    result = ctx.scraper.test_proxy(ProxyExit(id=saved.id, url="http://me:***@127.0.0.1:1"))
    assert used == [saved.url]
    assert not result["works"]
    assert "secret" not in result["message"]


def test_a_proxy_works_only_if_the_answer_is_an_address(monkeypatch):
    for text, works in (("192.0.2.1\n", True), ("<html>Sign in</html>", False)):
        page = SimpleNamespace(text=text)
        monkeypatch.setattr(Scraper, "get", lambda self, url, page=page, **kwargs: page)
        result = ctx.scraper.test_proxy(ProxyExit(url="http://127.0.0.1:1"))
        assert result["works"] == works
