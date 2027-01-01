"""The visits of the users, and how popular they make a novel."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from helpers import add_novel, add_user

from lncrawl.context import ctx
from lncrawl.dao import ActivityType, Novel


def popularity_of(novel: Novel) -> int:
    with ctx.db.session() as sess:
        return sess.get_one(Novel, novel.id).popularity


def test_visits_at_the_same_time_all_count():
    threads, visits = 8, 5
    user, novel = add_user(), add_novel(chapters=1)
    together = Barrier(threads, timeout=30)

    def visit(_: int) -> None:
        together.wait()
        for _ in range(visits):
            ctx.activity._record(user.id, ActivityType.NOVEL, novel.id)

    with ThreadPoolExecutor(threads) as pool:
        list(pool.map(visit, range(threads)))

    stats = ctx.activity.get_user_stats(user.id)
    assert stats.visits == {ActivityType.NOVEL: threads * visits}
    assert popularity_of(novel) == threads * visits


def test_a_visit_of_a_deleted_user_is_left_out():
    novel = add_novel(chapters=1)
    ctx.activity._record("deleted", ActivityType.NOVEL, novel.id)
    assert ctx.activity.get_user_stats("deleted").activity_count == 0
    assert popularity_of(novel) == 0
