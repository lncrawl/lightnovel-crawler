"""What the API answers when something failed."""

from types import SimpleNamespace

from helpers import add_novel, add_user, chapter_of
import pytest

from lncrawl.context import ctx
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
