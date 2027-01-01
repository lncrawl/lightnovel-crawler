"""Which job of the queue is next."""

from helpers import (
    add_novel,
    add_user,
    claim_all,
    end_step,
    get,
    request,
    steps_of,
)
import pytest
import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Job, JobPriority, JobStatus, OutputFormat, User, UserTier

TIERS = sorted(UserTier, key=lambda tier: tier.rank)


def start(job: Job) -> list[Job]:
    """Take the next job, which has to be *job*, and let it make its steps."""
    claimed = ctx.jobs.claim(False)
    assert claimed and claimed.id == job.id
    batch = ctx.jobs.fetch_many_chapters(
        ctx.users.get(job.user_id),
        parent_id=job.id,
    )
    end_step(job)
    claimed = ctx.jobs.claim(False)
    assert claimed and claimed.id == batch.id
    novel = ctx.novels.find_by_url(job.extra["url"])
    assert novel
    steps = ctx.jobs.add_chapters(batch, ctx.chapters.list_ids(novel_id=novel.id))
    end_step(batch)
    return steps


def test_every_tier_has_a_higher_priority_than_the_one_below():
    priorities = [request(add_user(tier)).priority for tier in TIERS]
    assert priorities == sorted(JobPriority)


def test_the_highest_tier_goes_first():
    requests = [request(add_user(tier)).id for tier in TIERS]
    assert claim_all() == requests[::-1]


def test_a_sponsorship_counts_as_much_as_a_tier():
    request(add_user(UserTier.SCHOLAR))
    sponsor = request(add_user(UserTier.READER, sponsor_tier=UserTier.SAGE))
    assert claim_all()[0] == sponsor.id


def test_steps_keep_the_priority_that_their_request_was_made_with():
    user = add_user(UserTier.SAGE)
    job = request(user)
    with ctx.db.session() as sess:
        sess.exec(sq.update(User).where(sq.col(User.id) == user.id).values(tier=UserTier.READER))
        sess.commit()
    start(job)
    assert {step.priority for step in steps_of(job)} == {JobPriority.HIGHEST}


def test_users_of_one_tier_take_turns():
    first, second = add_user(UserTier.SAGE), add_user(UserTier.SAGE)
    request(first)
    request(first)
    late = request(second)
    job = ctx.jobs.claim(False, busy_users=[first.id])
    assert job and job.id == late.id


def test_a_user_of_a_lower_tier_does_not_get_such_a_turn():
    sage, reader = add_user(UserTier.SAGE), add_user(UserTier.READER)
    request(reader)
    own = request(sage)
    job = ctx.jobs.claim(False, busy_users=[sage.id])
    assert job and job.id == own.id


def test_a_new_request_goes_before_the_steps_of_an_older_one():
    user = add_user(UserTier.SAGE)
    steps = start(request(user))
    late = request(user)
    assert claim_all() == [late.id, *(step.id for step in steps)]


def test_the_request_with_the_fewest_steps_left_goes_first():
    user = add_user(UserTier.SAGE)
    more = start(request(user, add_novel(5)))
    less = start(request(user, add_novel(3)))
    assert claim_all() == [step.id for step in (*less, *more)]


def test_steps_that_are_done_do_not_count():
    user = add_user(UserTier.SAGE)
    longer = start(request(user, add_novel(5)))
    for step in longer[:3]:
        claimed = ctx.jobs.claim(False)
        assert claimed and claimed.id == step.id
        end_step(step)
    shorter = start(request(user, add_novel(3)))
    assert claim_all() == [step.id for step in (*longer[3:], *shorter)]


def test_a_search_goes_by_its_steps_as_any_other_request():
    user = add_user(UserTier.SAGE)
    search = ctx.jobs.search_all_sources(user, "one")
    assert claim_all() == [search.id]
    sources = ctx.jobs.add_searches(search, "one", ["a.example", "b.example"])
    end_step(search)
    chapters = start(request(user, add_novel(3)))
    job = ctx.jobs.claim(False)
    assert job and job.id == sources[0].id

    # What it found is fetched too, and then it has more left than the other
    found = ctx.jobs.fetch_many_novels(user, "https://a.example/1", parent_id=job.id)
    ctx.jobs.fetch_novel(user, "https://a.example/1", parent_id=found.id)
    assert claim_all()[:3] == [step.id for step in chapters]


def test_the_oldest_goes_first_when_nothing_else_decides():
    requests = [request(add_user(UserTier.SAGE)).id for _ in range(5)]
    assert claim_all() == requests


def test_an_interrupted_job_keeps_its_place():
    requests = [request(add_user(UserTier.SAGE)).id for _ in range(3)]
    assert claim_all() == requests
    ctx.jobs.put_back([requests[2], requests[0]])
    assert claim_all() == [requests[0], requests[2]]


def test_a_job_waits_for_the_one_that_it_depends_on():
    user, novel = add_user(UserTier.SAGE), add_novel()
    first = request(user)
    second = ctx.jobs.fetch_latest(user, novel.id, depends_on=first.id)
    assert claim_all() == [first.id]
    end_step(first)
    assert claim_all() == [second.id]


def test_a_source_that_is_full_or_paused_does_not_hold_up_others():
    user = add_user(UserTier.SAGE)
    request(user, add_novel(site="full.example"))
    other = request(user, add_novel(site="free.example"))
    job = ctx.jobs.claim(False, blocked_domains=["full.example"])
    assert job and job.id == other.id
    assert ctx.jobs.claim(False, blocked_domains=["full.example"]) is None


@pytest.mark.parametrize("artifact", [True, False])
def test_e_books_have_a_runner_of_their_own(artifact):
    user, novel = add_user(UserTier.SAGE), add_novel()
    book = ctx.jobs.make_artifact(user, novel.id, OutputFormat.epub)
    other = request(user)
    assert claim_all(artifact) == [book.id if artifact else other.id]


def test_a_job_is_taken_only_once():
    job = request(add_user())
    assert claim_all() == [job.id]
    assert claim_all() == []
    assert get(job).status == JobStatus.RUNNING
