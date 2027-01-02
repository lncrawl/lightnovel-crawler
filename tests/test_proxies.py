"""The test of a proxy in the settings."""

import pytest
import requests
from scraper import Scraper

from lncrawl.context import ctx
from lncrawl.utils.proxy_tools import ProxyExit, ProxyKind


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


@pytest.mark.parametrize(("status", "works"), [(401, False), (404, True), (500, False)])
def test_the_api_of_a_tor_pool_is_tested_too(monkeypatch, status, works):
    answer = requests.Response()
    answer.status_code = status
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: answer)

    class Page:
        text = "ip=192.0.2.1\nloc=T1\n"

    monkeypatch.setattr(Scraper, "get", lambda self, url, **kwargs: Page())
    pool = ProxyExit(
        url="socks5h://127.0.0.1:1",
        kind=ProxyKind.torpool,
        api_url="http://127.0.0.1:2",
    )
    result = ctx.scraper.test_proxy(pool)
    assert result["works"] == works
    assert result.get("ip", "") == ("192.0.2.1" if works else "")
