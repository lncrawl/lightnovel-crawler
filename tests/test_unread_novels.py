"""What a user has read of the novels in a list: the filter for unread ones, and the counts."""

from typing import Any

from helpers import add_novel, add_user
from starlette.testclient import TestClient

from lncrawl.context import ctx
from lncrawl.dao import Library, Novel, User


def read(user: User, novel: Novel, chapters: int) -> None:
    ids = ctx.chapters.list_ids(novel_id=novel.id)
    ctx.history.add_until(user.id, ids[chapters - 1])


def set_chapter_count(novel: Novel, count: int) -> None:
    with ctx.db.session() as sess:
        sess.get_one(Novel, novel.id).chapter_count = count
        sess.commit()


def add_library(user: User, *novels: Novel, is_public: bool = False) -> Library:
    library = ctx.libraries.create(user, "Library", is_public=is_public)
    for novel in novels:
        ctx.libraries.add_novel(library.id, user, novel.id)
    return library


def get(user: User, path: str, **params: Any) -> Any:
    from lncrawl.server.app import app

    token = ctx.users.generate_token(user=user)
    response = TestClient(app, base_url="http://localhost").get(
        path,
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )
    response.raise_for_status()
    return response.json()


def ask(user: User, path: str, **params: Any) -> tuple[int, set[str]]:
    page = get(user, path, **params)
    return page["total"], {novel["id"] for novel in page["items"]}


def test_the_list_of_novels_keeps_those_that_were_started_and_not_finished():
    user, other = add_user(), add_user()
    partly, finished, by_other, never = (add_novel() for _ in range(4))
    read(user, partly, 8)
    read(user, finished, 10)
    read(other, by_other, 3)

    assert ask(user, "/api/novels", unread=True) == (1, {partly.id})
    assert ask(other, "/api/novels", unread=True) == (1, {by_other.id})
    assert ask(user, "/api/novels") == (4, {partly.id, finished.id, by_other.id, never.id})


def test_the_total_is_that_of_all_pages_and_other_filters_still_count():
    user = add_user()
    novels = [add_novel() for _ in range(3)]
    for novel in novels:
        read(user, novel, 1)

    total, found = ask(user, "/api/novels", unread=True, limit=1)
    assert (total, len(found)) == (3, 1)
    first = novels[0]
    assert ask(user, "/api/novels", unread=True, domain=first.domain) == (1, {first.id})


def test_a_finished_novel_comes_back_with_its_new_chapters():
    user, novel = add_user(), add_novel()
    library = add_library(user, novel)
    read(user, novel, 10)
    paths = ("/api/novels", f"/api/library/{library.id}/novels")
    for path in paths:
        assert ask(user, path, unread=True) == (0, set())

    set_chapter_count(novel, 12)
    for path in paths:
        assert ask(user, path, unread=True) == (1, {novel.id})


def test_a_library_also_keeps_the_novels_that_were_never_opened():
    user = add_user()
    partly, finished, never, empty, elsewhere = (add_novel() for _ in range(5))
    set_chapter_count(empty, 0)
    library = add_library(user, partly, finished, never, empty)
    read(user, partly, 8)
    read(user, finished, 10)
    read(user, elsewhere, 1)

    path = f"/api/library/{library.id}/novels"
    assert ask(user, path, unread=True) == (2, {partly.id, never.id})
    assert ask(user, path, unread=True, limit=1)[0] == 2
    assert ask(user, path) == (4, {partly.id, finished.id, never.id, empty.id})


def test_a_public_library_goes_by_what_the_visitor_has_read():
    owner, visitor = add_user(), add_user()
    novel = add_novel()
    library = add_library(owner, novel, is_public=True)
    read(owner, novel, 10)

    path = f"/api/library/{library.id}/novels"
    assert ask(owner, path, unread=True) == (0, set())
    assert ask(visitor, path, unread=True) == (1, {novel.id})


def test_the_counts_are_those_of_the_user_and_of_the_novels_asked_for():
    user, other = add_user(), add_user()
    partly, finished, never, not_asked = (add_novel() for _ in range(4))
    read(user, partly, 8)
    read(user, finished, 10)
    read(user, not_asked, 5)
    read(other, partly, 3)

    path = "/api/read-history/counts"
    novel_id = ",".join(novel.id for novel in (partly, finished, never))
    assert get(user, path, novel_id=novel_id) == {partly.id: 8, finished.id: 10}
    assert get(other, path, novel_id=novel_id) == {partly.id: 3}


def test_the_filter_does_not_change_the_size_of_a_library():
    user = add_user()
    partly, finished = add_novel(), add_novel()
    library = add_library(user, partly, finished)
    read(user, finished, 10)

    path = f"/api/library/{library.id}/novels"
    for unread in (False, True):
        ask(user, path, unread=unread)
        assert ctx.libraries.get(library.id, user).extra["novel_count"] == 2
