"""What the API answers when something failed."""

from types import SimpleNamespace

from helpers import add_novel, add_user, chapter_of
import pytest
from starlette.testclient import TestClient

from lncrawl.context import ctx
from lncrawl.enums import UserRole
from lncrawl.exceptions import AbortedException, ServerError
from lncrawl.server.api import chapters


def test_only_an_administrator_gets_the_stack_trace_of_a_chapter():
    user, chapter_id = add_user(), chapter_of(add_novel(chapters=1))
    for asker, is_told in ((user, False), (ctx.users.get_admin(), True)):
        job = ctx.jobs.fetch_chapter(asker, chapter_id)
        with ctx.db.session() as sess:
            ctx.jobs._fail(sess, job.id, "It failed", {"traceback": "File C:/server/app.py"})
            sess.commit()
        fetched = chapters.fetch_chapter(asker, chapter_id)
        read = chapters.read_chapter(chapter_id, asker, language=None, auto_fetch=True).job
        for found in (fetched, read):
            assert found and (found.id, found.error) == (job.id, "It failed")
            assert ("traceback" in found.extra) == is_told


def test_an_update_of_the_sources_says_that_there_is_no_connection(monkeypatch):
    def no_answer(url, **kwargs):
        raise AbortedException()

    def refresh():
        ctx.http.get("https://example.com/version", time_limit=5.0)

    monkeypatch.setattr(ctx.scraper, "plain", lambda: SimpleNamespace(get=no_answer))
    monkeypatch.setattr(ctx.sources, "refresh", refresh)
    with pytest.raises(ServerError) as error:
        ctx.admin.update_sources()
    assert error.value.status_code == 503
    assert "example.com" in str(error.value)


def ask_as_admin(
    method: str,
    path: str,
    scopes: list[UserRole],
    address: str = "127.0.0.1",
    **kwargs,
) -> int:
    from lncrawl.server.app import app

    token = ctx.users.generate_token(
        user=ctx.users.get_admin(),
        scopes=scopes,
    )
    client = TestClient(
        app,
        base_url="http://localhost:31580",
        client=(address, 50000),
    )
    response = client.request(
        method,
        path,
        headers={"Authorization": f"Bearer {token}"},
        **kwargs,
    )
    return response.status_code


def test_only_the_window_of_the_desktop_app_opens_a_link_in_the_default_browser(monkeypatch):
    from lncrawl.server.api import app_links

    opened: list[str] = []
    monkeypatch.setattr(app_links, "open_link", lambda url: not opened.append(url))

    def ask(url: str, scopes: list[UserRole], address: str = "127.0.0.1") -> int:
        return ask_as_admin(
            "POST",
            "/api/app-link",
            scopes,
            address,
            json={"url": url},
        )

    page = "https://github.com/sponsors/someone?o=esb"
    assert ask(page, []) == 403
    assert ask(page, [UserRole.LOCAL], address="203.0.113.7") == 403
    assert ask("file:///C:/Windows/System32/calc.exe", [UserRole.LOCAL]) == 422
    assert opened == []
    assert ask(page, [UserRole.LOCAL]) == 200
    assert opened == [page]


def test_only_the_window_of_the_desktop_app_installs_an_update(monkeypatch):
    done: list[str] = []
    monkeypatch.setattr(ctx.updates, "info", lambda: done.append("info"))
    monkeypatch.setattr(ctx.updates, "install", lambda: done.append("install"))
    monkeypatch.setattr(ctx.updates, "cancel", lambda: done.append("cancel"))
    routes = (
        ("GET", "/api/app-update"),
        ("POST", "/api/app-update/install"),
        ("DELETE", "/api/app-update/install"),
    )

    for method, path in routes:
        assert ask_as_admin(method, path, []) == 403
    assert done == []
    for method, path in routes:
        assert ask_as_admin(method, path, [UserRole.LOCAL]) == 200
    assert done == ["info", "install", "cancel"]
