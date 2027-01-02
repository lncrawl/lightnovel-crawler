"""One request that makes the e-books of many volumes."""

from types import SimpleNamespace

from helpers import add_novel, add_user, get, steps_of
from pydantic import ValidationError
import pytest
import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Artifact, Chapter, Novel, OutputFormat, User, UserTier, Volume
from lncrawl.exceptions import ServerError
from lncrawl.server.api.jobs import _ensure_replay_allowed, make_artifacts
from lncrawl.server.models import MakeArtifactsRequest

EPUB, JSON, PDF = OutputFormat.epub, OutputFormat.json, OutputFormat.pdf


@pytest.fixture
def novel() -> Novel:
    """Three volumes, and nothing downloaded of the second."""
    novel = add_novel(2, volumes=3)
    with ctx.db.session() as sess:
        rows = sq.select(Chapter, Volume.serial).join(
            Volume, sq.col(Volume.id) == Chapter.volume_id
        )
        for chapter, volume in sess.exec(rows.where(Chapter.novel_id == novel.id)):
            if volume != 2:
                chapter.is_done = True
                ctx.files.save_text(chapter.content_file, "text")
        sess.commit()
    return novel


def ask(user: User, novel: Novel, *formats: OutputFormat, **volumes):
    body = MakeArtifactsRequest(novel_id=novel.id, formats=list(formats or [EPUB]), **volumes)
    return make_artifacts(user, body)


def made_of(job) -> list[tuple[int | None, str]]:
    return sorted((child.extra["volume"], child.extra["format"]) for child in steps_of(job))


def test_each_downloaded_volume_gets_its_books(runners, novel):
    job = ask(add_user(UserTier.SCHOLAR), novel, EPUB, JSON, all_volumes=True)
    runners().assert_each_ran_once(job)
    assert made_of(job) == [(1, EPUB), (1, JSON), (3, EPUB), (3, JSON)]


def test_a_converted_book_waits_for_the_epub_of_its_own_volume(runners, novel):
    job = ask(add_user(UserTier.SCHOLAR), novel, PDF, volumes=[3, 1, 3])
    runners().assert_each_ran_once(job)
    books = {(child.extra["volume"], child.extra["format"]): child for child in steps_of(job)}
    assert sorted(books) == [(1, EPUB), (1, PDF), (3, EPUB), (3, PDF)]
    for volume in (1, 3):
        assert books[volume, PDF].depends_on == books[volume, EPUB].id


@pytest.mark.parametrize("tier", list(UserTier))
def test_many_volumes_are_for_scholars_and_above(novel, tier):
    user = add_user(tier)
    sage = ask(add_user(UserTier.SAGE), novel, volumes=[1, 3])
    requests = (
        lambda: ask(user, novel, all_volumes=True),
        lambda: ask(user, novel, volumes=[1, 3]),
        lambda: _ensure_replay_allowed(user, sage),
    )
    for request in requests:
        if tier.rank >= UserTier.SCHOLAR.rank:
            request()
            continue
        with pytest.raises(ServerError) as refused:
            request()
        assert refused.value.upgrade == {"tier": tier, "needs": UserTier.SCHOLAR}


def test_everyone_can_make_one_volume_or_the_novel(runners, novel):
    pool, user = runners(), add_user()
    requests = [ask(user, novel, volume=1), ask(user, novel, volumes=[3]), ask(user, novel)]
    pool.assert_each_ran_once(*requests)
    assert [made_of(job) for job in requests] == [[(1, EPUB)], [(3, EPUB)], [(None, EPUB)]]


def test_a_job_names_its_volume_for_its_page(runners, novel):
    def named(job) -> int | None:
        id = job.extra.get("volume_id")
        return ctx.volumes.get(id).serial if id else None

    user = add_user(UserTier.SCHOLAR)
    both, one, other, whole = (
        ask(user, novel, all_volumes=True),
        ask(user, novel, volume=1),
        ask(user, novel, volumes=[3]),
        ask(user, novel),
    )
    runners().run()
    assert [named(job) for job in (both, one, other, whole)] == [None, 1, 3, None]
    assert sorted(named(child) or 0 for child in steps_of(both)) == [1, 3]


def test_a_volume_without_chapters_is_refused(novel):
    user = add_user(UserTier.SAGE)
    for volumes in ({"volumes": [1, 2]}, {"volumes": [9]}):
        with pytest.raises(ServerError):
            ask(user, novel, **volumes)
    with pytest.raises(ServerError):
        ask(user, add_novel(), all_volumes=True)


def test_only_one_choice_of_volumes_is_taken():
    for volumes in ({"volume": 1, "volumes": [2]}, {"volumes": [2], "all_volumes": True}):
        with pytest.raises(ValidationError):
            MakeArtifactsRequest(novel_id="any", formats=[EPUB], **volumes)


def test_the_mail_lists_the_book_of_each_volume(runners, novel, monkeypatch):
    from lncrawl.services.notifications.artifact_success import ArtifactSuccessMail

    def make(novel_id, job_id, user_id, format, volume, **kwargs):
        file = f"novels/{novel_id}/{volume}.{format}"
        artifact = Artifact(
            novel_id=novel_id,
            job_id=job_id,
            user_id=user_id,
            format=format,
            volume=volume,
            file_name=f"{volume}.{format}",
        )
        ctx.files.save_text(artifact.output_file, file)
        with ctx.db.session() as sess:
            sess.add(artifact)
            sess.commit()
        return artifact

    sent: list[str] = []
    monkeypatch.setattr(ctx.binder, "make_artifact", make)
    monkeypatch.setattr(
        ctx, "mail", SimpleNamespace(send=lambda to, subject, body: sent.append(body))
    )
    user = add_user(UserTier.SCHOLAR)
    job = ask(user, novel, all_volumes=True)
    runners().run()
    files = [item.output_file for item in ctx.artifacts.list_made_by(job.id)]
    assert len(files) == 2
    ArtifactSuccessMail().send(user, get(job))
    assert all(file in sent[0] for file in files)
