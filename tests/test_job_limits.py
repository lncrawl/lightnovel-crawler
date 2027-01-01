"""How many requests a user can have open, and how many of them run."""

from helpers import add_novel, add_user, chapter_of, claim_all, end_step, get, request
import pytest

from lncrawl.context import ctx
from lncrawl.dao import JobStatus, LanguageCode, OutputFormat, UserTier
from lncrawl.exceptions import ServerError, ServerErrors

OPEN = {
    UserTier.READER: 3,
    UserTier.BOOKWORM: 10,
    UserTier.COLLECTOR: 25,
    UserTier.SCHOLAR: 100,
}
RUNNING = {
    UserTier.READER: 1,
    UserTier.BOOKWORM: 2,
    UserTier.COLLECTOR: 3,
    UserTier.SCHOLAR: 5,
}


def by_tier(tiers):
    return pytest.mark.parametrize("tier", tiers, ids=lambda tier: tier.name.lower())


def refusal(ask, *args) -> ServerError:
    with pytest.raises(ServerError) as error:
        ask(*args)
    return error.value


# ------------------------------------------------------------
# Open requests
# ------------------------------------------------------------


@by_tier(OPEN)
def test_a_request_over_the_open_limit_is_refused(tier):
    user, novel = add_user(tier), add_novel()
    for _ in range(OPEN[tier]):
        last = request(user, novel)
    assert refusal(request, user, novel).detail == ServerErrors.job_limit_reached.detail
    assert ctx.jobs.list(user_id=user.id).total == OPEN[tier]

    ctx.jobs.cancel(last.id)
    request(user, novel)


def test_a_sage_has_no_open_limit():
    user, novel = add_user(UserTier.SAGE), add_novel()
    for _ in range(max(OPEN.values()) + 1):
        request(user, novel)


def test_the_steps_of_a_request_are_not_refused():
    user = add_user()
    job = request(user)
    ids = ctx.chapters.list_ids(novel_id=add_novel(30).id)
    assert len(ctx.jobs.add_chapters(job, ids)) == 30
    request(user)


def test_a_chapter_can_be_read_when_all_other_requests_are_used():
    user, novel = add_user(), add_novel()
    for _ in range(OPEN[UserTier.READER]):
        request(user, novel)
    ctx.jobs.fetch_chapter(user, chapter_of(novel))
    ctx.jobs.translate_chapter(user, chapter_of(novel), LanguageCode.english)


def test_chapters_that_are_read_have_a_limit_of_their_own():
    user, novel = add_user(), add_novel()
    for _ in range(10):
        ctx.jobs.fetch_chapter(user, chapter_of(novel))
    refusal(ctx.jobs.fetch_chapter, user, chapter_of(novel))
    request(user, novel)


def test_a_second_search_is_refused_but_no_other_request():
    user = add_user()
    ctx.jobs.search_all_sources(user, "one")
    refusal(ctx.jobs.search_all_sources, user, "two")
    request(user)


# ------------------------------------------------------------
# Running requests
# ------------------------------------------------------------


@by_tier(RUNNING)
def test_only_so_many_requests_of_a_user_run(tier):
    user, novel = add_user(tier), add_novel()
    requests = [request(user, novel) for _ in range(min(OPEN[tier], 8))]
    limit = RUNNING[tier]
    assert claim_all() == [job.id for job in requests[:limit]]

    end_step(requests[0])
    assert claim_all() == [job.id for job in requests[limit : limit + 1]]


def test_all_requests_of_a_sage_run():
    user, novel = add_user(UserTier.SAGE), add_novel()
    requests = [request(user, novel).id for _ in range(12)]
    assert claim_all() == requests


def test_the_limit_of_one_user_does_not_hold_up_another():
    first, second = add_user(), add_user()
    requests = [request(first), request(first), request(second)]
    assert claim_all() == [requests[0].id, requests[2].id]


def test_a_request_runs_until_its_last_step_ends():
    user = add_user()
    job, waiting = request(user), request(user)
    claim_all()
    step = ctx.jobs.fetch_many_chapters(user, parent_id=job.id)
    end_step(job)
    assert claim_all() == [step.id]
    end_step(step)
    assert get(job).status == JobStatus.SUCCESS
    assert claim_all() == [waiting.id]


def test_a_canceled_request_makes_room():
    user = add_user()
    job, waiting = request(user), request(user)
    claim_all()
    ctx.jobs.cancel(job.id)
    assert claim_all() == [waiting.id]


def test_a_chapter_to_read_does_not_wait():
    user, novel = add_user(), add_novel()
    request(user)
    assert len(claim_all()) == 1
    chapter = ctx.jobs.fetch_chapter(user, chapter_of(novel))
    translation = ctx.jobs.translate_chapter(user, chapter_of(novel), LanguageCode.english)
    assert set(claim_all()) == {chapter.id, translation.id}


def test_a_search_waits_for_the_older_requests():
    user = add_user()
    running, older = request(user), request(user)
    search = ctx.jobs.search_all_sources(user, "one")
    assert claim_all() == [running.id]
    end_step(running)
    assert claim_all() == [older.id]
    end_step(older)
    assert claim_all() == [search.id]


def test_other_requests_wait_for_a_search():
    user = add_user()
    search = ctx.jobs.search_all_sources(user, "one")
    job = request(user)
    assert claim_all() == [search.id]
    end_step(search)
    assert claim_all() == [job.id]


def test_an_e_book_counts_as_any_other_request():
    user, novel = add_user(), add_novel()
    job = request(user)
    book = ctx.jobs.make_artifact(user, novel.id, OutputFormat.epub)
    assert (claim_all(), claim_all(artifact=True)) == ([job.id], [])
    end_step(job)
    assert claim_all(artifact=True) == [book.id]


def test_a_request_that_waits_for_another_one_holds_no_place():
    user, novel = add_user(), add_novel()
    other = request(add_user())
    waits = ctx.jobs.fetch_latest(user, novel.id, depends_on=other.id)
    own = request(user)
    assert claim_all() == [other.id, own.id]
    assert get(waits).status == JobStatus.PENDING


# ------------------------------------------------------------
# What a refusal offers
# ------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "count", "needs"),
    [
        (UserTier.READER, 3, UserTier.BOOKWORM),
        (UserTier.READER, 30, UserTier.SCHOLAR),
        (UserTier.BOOKWORM, 10, UserTier.COLLECTOR),
        (UserTier.COLLECTOR, 25, UserTier.SCHOLAR),
        (UserTier.SCHOLAR, 100, UserTier.SAGE),
    ],
)
def test_a_refusal_names_the_lowest_tier_that_is_enough(tier, count, needs):
    error = ctx.tier.job_limit_reached(add_user(tier), count)
    assert error.upgrade == {"tier": tier, "needs": needs}


def test_a_sponsorship_raises_the_limits():
    user, novel = add_user(sponsor_tier=UserTier.BOOKWORM), add_novel()
    for _ in range(OPEN[UserTier.READER] + 1):
        request(user, novel)
    assert len(claim_all()) == RUNNING[UserTier.BOOKWORM]
