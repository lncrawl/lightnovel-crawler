"""The cleanup of requests that are stuck."""

from helpers import add_user, claim_all, end_step, get, request
import pytest
import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Job, JobStatus, UserTier
from lncrawl.services.system.scrubber import cleanup_tasks
from lncrawl.utils.time_utils import current_timestamp

HOUR = 3600 * 1000


@pytest.fixture
def stuck():
    return next(task for task in cleanup_tasks() if task.key == "stuck")


def make_older(hours: int) -> None:
    time = current_timestamp() - hours * HOUR
    with ctx.db.session() as sess:
        sess.exec(
            sq.update(Job).values(
                created_at=time,
                updated_at=time,
                started_at=sq.case((sq.col(Job.started_at).is_not(None), time)),
                finished_at=sq.case((sq.col(Job.finished_at).is_not(None), time)),
            )
        )
        sess.commit()


def test_a_request_without_progress_is_canceled(stuck):
    job = request(add_user())
    claim_all()
    make_older(15)
    assert stuck.count() == 0
    make_older(17)
    assert (stuck.count(), stuck.run()) == (1, 1)
    assert get(job).status == JobStatus.CANCELED


def test_a_request_whose_steps_wait_for_their_turn_is_not_stuck(stuck):
    user = add_user(UserTier.SAGE)
    job = request(user)
    claim_all()
    step = ctx.jobs.fetch_many_chapters(user, parent_id=job.id)
    end_step(job)
    make_older(17)
    assert stuck.count() == 0

    assert claim_all() == [step.id]
    make_older(17)
    assert stuck.count() == 1


def test_a_request_that_has_not_started_is_not_stuck(stuck):
    request(add_user())
    make_older(1000)
    assert stuck.count() == 0
