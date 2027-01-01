"""The app for the tests, with a data folder and a database of its own.

Both are set before the app is imported, so that nothing that a shell or a `.env` names is used, and
no test can reach the library of whoever runs it. `TEST_DATABASE_URL` names a database server to run
on in place of SQLite, where a new database is made and dropped again.
"""

import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import uuid

import pytest
import sqlalchemy as sa

_FOLDER = Path(tempfile.mkdtemp(prefix="lncrawl-tests-"))
_SERVER = os.getenv("TEST_DATABASE_URL")

_DATABASE = f"lncrawl_test_{uuid.uuid4().hex[:12]}"

os.environ.pop("LNCRAWL_CONFIG", None)
os.environ["LNCRAWL_DATA_PATH"] = str(_FOLDER)
if _SERVER:
    _URL = sa.make_url(_SERVER).set(database=_DATABASE)
    os.environ["DATABASE_URL"] = _URL.render_as_string(hide_password=False)
else:
    os.environ["DATABASE_URL"] = f"sqlite:///{(_FOLDER / 'sqlite.db').as_posix()}"


def _do_not_wait_for_the_disk(connection, _record) -> None:
    connection.execute("PRAGMA synchronous=OFF")


@pytest.fixture(scope="session", autouse=True)
def app():
    from lncrawl.context import ctx

    if not _SERVER:
        sa.event.listen(sa.Engine, "connect", _do_not_wait_for_the_disk)
    ctx.sources.load = lambda *args: None  # nothing is read from a site, or from the definitions
    ctx.setup()
    assert ctx.config.db.url == os.environ["DATABASE_URL"]
    yield ctx
    ctx.destroy()
    if _SERVER:
        server = sa.create_engine(_SERVER, isolation_level="AUTOCOMMIT")
        with server.connect() as connection:
            connection.execute(sa.text(f"DROP DATABASE {_DATABASE}"))
        server.dispose()
    shutil.rmtree(_FOLDER, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean(app):
    """Start every test with an empty queue, and without novels or users."""
    import sqlmodel as sq

    from lncrawl.dao import Job, Novel, User, UserRole
    from lncrawl.services.scheduler import runner

    yield
    app.scheduler.stop()
    with app.db.session() as sess:
        sess.exec(sq.delete(Job))
        sess.exec(sq.delete(Novel))
        sess.exec(sq.delete(User).where(sq.col(User.role) != UserRole.ADMIN))
        sess.commit()
    for state in (runner._queue, runner._idle_until, runner._unsaved):
        state.clear()
    runner.JobRunner.pause(False)
    app.pauses._pauses.clear()


@pytest.fixture(autouse=True)
def sites(app, monkeypatch):
    """Sites that answer at once. What is in this dict is the requests in a second of a site."""
    from lncrawl.services.crawling.crawler import Crawler

    rates: dict[str, float] = {}

    def get_crawler(domain):
        return type("Site", (Crawler,), {"request_rate_limit": rates.get(domain, 3.0)})

    def get_source(domain):
        return SimpleNamespace(domain=domain, url=f"https://{domain}/", can_search=True)

    def fetch_novel(user_id, url, signal, **kwargs):
        return app.novels.find_by_url(url) or SimpleNamespace(id="new")

    def fetch_chapter(user_id, chapter_id, signal, **kwargs):
        chapter = app.chapters.get(chapter_id)
        return SimpleNamespace(
            id=chapter.id,
            title=chapter.title,
            novel_id=chapter.novel_id,
            is_available=True,
        )

    def search_novel(user_id, query, domain, signal, **kwargs):
        return [SimpleNamespace(title=query, url=f"https://{domain}/{query}", info="")]

    def made(*args, **kwargs):
        return SimpleNamespace(id="made", is_available=True)

    monkeypatch.setattr(app.sources, "get_crawler", get_crawler)
    monkeypatch.setattr(app.sources, "find_source", get_crawler)
    monkeypatch.setattr(app.sources, "get_source", get_source)
    monkeypatch.setattr(app.scraper, "unchanged", lambda *args: False)
    monkeypatch.setattr(app.crawler, "fetch_novel", fetch_novel)
    monkeypatch.setattr(app.crawler, "fetch_chapter", fetch_chapter)
    monkeypatch.setattr(app.crawler, "fetch_image", made)
    monkeypatch.setattr(app.crawler, "search_novel", search_novel)
    monkeypatch.setattr(app.binder, "make_artifact", made)
    monkeypatch.setattr(app.artifacts, "get_epub", made)
    return rates


@pytest.fixture
def runners(monkeypatch):
    """Make a number of runners, in place of those that the settings name."""
    from helpers import Runners

    from lncrawl.config import SchedulerConfig

    def make(count: int = 5) -> Runners:
        monkeypatch.setattr(SchedulerConfig, "runner_concurrency", count)
        return Runners(count)

    return make
