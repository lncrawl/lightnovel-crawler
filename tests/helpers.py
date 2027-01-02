"""Users, novels and runners for the tests of the job queue."""

from collections import Counter
from collections.abc import Callable
from itertools import count
from threading import Event
import time

import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Chapter, ChapterImage, Job, Novel, User, UserTier, Volume
from lncrawl.services.scheduler import runner
from lncrawl.services.scheduler.handlers import run_job

_numbers = count(1)


def add_user(tier: UserTier = UserTier.READER, **values) -> User:
    user = User(
        email=f"user{next(_numbers)}@example.com",
        password="",
        tier=tier,
        **values,
    )
    with ctx.db.session() as sess:
        sess.add(user)
        sess.commit()
    return user


def add_novel(
    chapters: int = 10,
    *,
    site: str | None = None,
    volumes: int = 1,
    images: int = 0,
) -> Novel:
    """A novel with *chapters* in each of its *volumes*, and *images* in each of these."""
    number = next(_numbers)
    site = site or f"site{number}.example"
    novel = Novel(
        domain=site,
        url=f"https://{site}/{number}",
        title=f"Novel {number}",
        chapter_count=volumes * chapters,
    )
    rows: list[sq.SQLModel] = []
    for serial in range(volumes):
        volume = Volume(novel_id=novel.id, serial=serial + 1, title="")
        rows.append(volume)
        for n in range(serial * chapters, (serial + 1) * chapters):
            chapter = Chapter(
                novel_id=novel.id,
                volume_id=volume.id,
                serial=n + 1,
                url=f"{novel.url}/{n}",
                title="",
            )
            rows.append(chapter)
            rows.extend(
                ChapterImage(novel_id=novel.id, chapter_id=chapter.id, url=f"{chapter.url}/{i}")
                for i in range(images)
            )
    with ctx.db.session() as sess:
        sess.add(novel)
        sess.flush()
        for kind in (Volume, Chapter, ChapterImage):
            sess.add_all(row for row in rows if isinstance(row, kind))
            sess.flush()
        sess.commit()
    return novel


def chapter_of(novel: Novel) -> str:
    return ctx.chapters.list_ids(novel_id=novel.id)[0]


def request(user: User, novel: Novel | None = None) -> Job:
    """Ask for all of a novel. Requests are in the order of their times, so no two share one."""
    time.sleep(0.002)
    return ctx.jobs.fetch_novel(user, (novel or add_novel()).url, full=True)


def get(job: Job) -> Job:
    return ctx.jobs.get(job.id)


def steps_of(job: Job) -> list[Job]:
    """Every job under a request, however deep."""
    found: list[Job] = []
    above = [job.id]
    while above:
        children = [child for id in above for child in ctx.jobs.get_children(id)]
        found += children
        above = [child.id for child in children]
    return found


def end_step(job: Job) -> None:
    """Count the own step of a job as done."""
    with ctx.db.session() as sess:
        ctx.jobs._count_step(sess, job.id)
        sess.commit()


def claim_all(artifact: bool = False) -> list[str]:
    """Take jobs until nothing may start, and end none of them."""
    claimed = []
    while job := ctx.jobs.claim(artifact):
        claimed.append(job.id)
    return claimed


class Runners:
    """The runners of the scheduler without threads, so that every run has the same order.

    The job that was held the longest ends first, and then its runner takes the next. Time is counted
    in steps: how many jobs ended.
    """

    def __init__(self, number: int) -> None:
        self.number = number
        self.artifact = [False] * number + [True]  # the last one makes e-books
        self.held: list[tuple[Job, Event, int]] = []
        self.started: list[Job] = []
        self.ended = 0

    def fill(self) -> None:
        """Let every runner that is free take a job."""
        busy = {index for *_, index in self.held}
        for index, artifact in enumerate(self.artifact):
            claimed = None if index in busy else runner.JobRunner._claim_next(Event(), artifact)
            if claimed:
                self.held.append((*claimed, index))
                self.started.append(claimed[0])

    def step(self) -> bool:
        """End one job. False when there is none."""
        self.fill()
        if not self.held:
            return False
        job, signal, _ = self.held.pop(0)
        run_job(job, signal)
        with runner._lock:
            runner._release(job.id, signal)
        self.ended += 1
        self.fill()
        return True

    def run(self, until: Callable[[], bool] = lambda: False) -> int:
        """Go on *until* something is true or all is done. Returns how many steps that took."""
        began = self.ended
        while not until() and self.step():
            pass
        return self.ended - began

    def steps_to_start(self, job: Job) -> int:
        return self.run(lambda: any(job.id == other.id for other in self.started))

    def steps_to_end(self, job: Job) -> int:
        return self.run(lambda: get(job).is_done)

    def assert_each_ran_once(self, *requests: Job) -> None:
        """Run the rest, and check that no job of *requests* was left out or ran twice."""
        self.run()
        wanted = {job.id for request in requests for job in (request, *steps_of(request))}
        assert Counter(job.id for job in self.started) == Counter(wanted)
        for job in map(get, requests):
            assert (job.status.name, job.failed) == ("SUCCESS", 0)
            assert job.done == job.total == 1 + len(steps_of(job))
