"""What the README promises about the databases."""

import pytest
import sqlmodel as sq

from lncrawl.config import DatabaseConfig
from lncrawl.context import ctx
from lncrawl.dao import Novel, Tag


@pytest.mark.parametrize(
    ("address", "driver"),
    [
        ("mysql://me:p%40ss@db/lncrawl", "mysql+pymysql"),
        ("mariadb://me:p%40ss@db/lncrawl", "mysql+pymysql"),
        ("postgresql+psycopg://me:p%40ss@db/lncrawl", "postgresql+psycopg"),
    ],
)
def test_an_address_gets_the_driver_of_the_app(monkeypatch, address, driver):
    monkeypatch.setattr(DatabaseConfig, "url", address)
    url = ctx.db.url
    assert url.drivername == driver
    assert (url.username, url.password, url.host, url.database) == ("me", "p@ss", "db", "lncrawl")
    url.get_dialect().import_dbapi()


def test_long_texts_are_kept():
    address, title = f"https://a.com/{'n' * 700}", "龍の物語 🐉" * 200
    with ctx.db.session() as sess:
        sess.add(Novel(id="long", domain="a.com", url=address, title=title))
        sess.commit()
    with ctx.db.session() as sess:
        novel = sess.get_one(Novel, "long")
        assert (novel.url, novel.title) == (address, title)


def test_capitals_make_another_address_and_another_tag():
    with ctx.db.session() as sess:
        sess.add_all(
            [
                Novel(id="1", domain="a.com", url="https://a.com/x", title="small"),
                Novel(id="2", domain="a.com", url="https://a.com/X", title="large"),
                Tag(name="magic"),
                Tag(name="Magic"),
            ]
        )
        sess.flush()
        found = sess.exec(sq.select(Novel.title).where(Novel.url == "https://a.com/X")).all()
        assert found == ["large"]
        sess.rollback()
