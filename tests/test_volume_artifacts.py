from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session, SQLModel, create_engine, select

from lncrawl.context import ctx
from lncrawl.dao import Artifact, Chapter, JobStatus, Novel, User, Volume
from lncrawl.enums import JobPriority, OutputFormat
from lncrawl.exceptions import ServerErrors, get_exception_handlers
from lncrawl.server.api.jobs import completed_files, router
from lncrawl.server.models.job import MakeArtifactsRequest
from lncrawl.server.security import ensure_user
from lncrawl.services.binder.service import BinderService
from lncrawl.services.chapters import ChapterService
from lncrawl.services.file import FileService
from lncrawl.services.jobs.service import JobService
from lncrawl.services.novels import NovelService
from lncrawl.services.scheduler.handlers.artifact import ArtifactHandler
from lncrawl.services.scheduler.handlers.artifact_batch import ArtifactBatchHandler
from lncrawl.services.volumes import VolumeService


class VolumeArtifactTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = Path(directory.name)
        engine = create_engine(
            f"sqlite:///{(data / 'test.db').as_posix()}",
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        self.user = User(email="test@example.invalid", password="unused")
        tier = Mock(
            max_active_jobs=Mock(return_value=None),
            max_active_search_jobs=Mock(return_value=None),
            job_priority=Mock(return_value=JobPriority.LOW),
            enabled_formats=Mock(return_value={OutputFormat.epub, OutputFormat.pdf}),
        )
        # Never initialize the application's real data directory, accounts or network services.
        context = patch.dict(
            ctx.__dict__,
            {
                "config": SimpleNamespace(app=SimpleNamespace(app_dir=data)),
                "db": SimpleNamespace(
                    session=lambda **kw: Session(engine, expire_on_commit=False, **kw)
                ),
                "files": FileService(),
                "volumes": VolumeService(),
                "chapters": ChapterService(),
                "novels": NovelService(),
                "jobs": JobService(),
                "binder": BinderService(),
                "users": Mock(get=Mock(return_value=self.user)),
                "tier": tier,
                "activity": Mock(),
                "job_notifier": Mock(),
                "logger": Mock(),
                "images": Mock(list=Mock(return_value=[])),
            },
        )
        context.start()
        self.addCleanup(context.stop)
        self.novel = Novel(
            domain="example.invalid",
            url="https://example.invalid/test",
            title="Fixture",
            language="en",
        )
        self.empty_novel = Novel(
            domain="example.invalid", url="https://example.invalid/empty", title="Empty"
        )
        with ctx.db.session() as session:
            session.add_all([self.user, self.novel, self.empty_novel])
            # Deliberately non-consecutive volumes, one not downloaded, one stale DB flag.
            for volume_serial, chapter_serial, available, done in [
                (0, 7, True, True),
                (2, 8, True, True),
                (5, 9, False, False),
                (6, 10, False, True),
            ]:
                volume = Volume(
                    novel_id=self.novel.id,
                    serial=volume_serial,
                    title=f"Volume {volume_serial}",
                    chapter_count=1,
                )
                chapter = Chapter(
                    novel_id=self.novel.id,
                    volume_id=volume.id,
                    serial=chapter_serial,
                    url=f"https://example.invalid/chapter/{chapter_serial}",
                    title=f"Chapter {chapter_serial}",
                    is_done=done,
                )
                session.add_all([volume, chapter])
                if available:
                    ctx.files.save_text(
                        chapter.content_file, f"<p>Synthetic marker {chapter_serial}</p>"
                    )
            session.commit()
        app = FastAPI(exception_handlers=get_exception_handlers())
        app.include_router(router, prefix="/api/job")
        app.dependency_overrides[ensure_user] = lambda: self.user
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def request(self, **kwargs):
        response = self.client.post(
            "/api/job/create/make-artifacts",
            json={
                "novel_id": self.novel.id,
                "formats": [OutputFormat.epub.value],
                **kwargs,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return ctx.jobs.get(response.json()["id"])

    def test_api_all_volumes_makes_distinct_local_epubs(self):
        job = self.request(all_volumes=True)
        self.assertEqual(job.extra["volume_serials"], [0, 2])
        self.assertTrue(ArtifactBatchHandler(job).process())
        children = ctx.jobs.get_children(job.id)
        self.assertEqual({child.extra["volume"] for child in children}, {0, 2})
        self.assertEqual(len(children), 2)
        for child in children:
            self.assertTrue(ArtifactHandler(child).process())
        updated = ctx.jobs.get(job.id)
        self.assertEqual(updated.status, JobStatus.SUCCESS)
        with ctx.db.session() as session:
            artifacts = list(session.exec(select(Artifact)).all())
        self.assertEqual(len(artifacts), 2)
        self.assertEqual({artifact.volume for artifact in artifacts}, {0, 2})
        identifiers = set()
        for artifact in artifacts:
            expected = 7 if artifact.volume == 0 else 8
            forbidden = 8 if expected == 7 else 7
            self.assertTrue(artifact.file_name.endswith(f".Vol_{artifact.volume:03}.epub"))
            with ZipFile(ctx.files.resolve(artifact.output_file)) as book:
                self.assertIsNone(book.testzip())
                names = book.namelist()
                self.assertTrue(any(f"chapter_{expected:05}.xhtml" in n for n in names))
                self.assertFalse(any(f"chapter_{forbidden:05}.xhtml" in n for n in names))
                opf = book.read(next(n for n in names if n.endswith(".opf"))).decode()
                identity = f"{self.novel.id}-volume-{artifact.volume}"
                self.assertIn(identity, opf)
                identifiers.add(identity)
        self.assertEqual(len(identifiers), 2)
        self.assertFalse(any(artifact.volume is None for artifact in artifacts))
        url = f"/api/job/{job.id}/volume-artifacts.zip"
        response = self.client.get(url)
        self.assertEqual(
            response.status_code, 200, response.text if not response.is_success else ""
        )
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                set(archive.namelist()), {artifact.file_name for artifact in artifacts}
            )
            for artifact in artifacts:
                self.assertEqual(
                    archive.read(artifact.file_name),
                    ctx.files.resolve(artifact.output_file).read_bytes(),
                )
        ctx.files.resolve(artifacts[0].output_file).unlink()
        self.assertEqual(self.client.get(url).status_code, 409)

    def completed_volume_export(self):
        job = self.request(all_volumes=True)
        self.assertTrue(ArtifactBatchHandler(job).process())
        for child in ctx.jobs.get_children(job.id):
            self.assertTrue(ArtifactHandler(child).process())
        return job

    def test_zip_rejects_replacement_after_validation(self):
        job = self.completed_volume_export()

        def validate_then_replace(*args, **kwargs):
            files = completed_files(*args, **kwargs)
            assert files is not None
            path = files[0][0]
            before = path.stat()
            data = path.read_bytes()
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(bytes([data[0] ^ 1]) + data[1:])
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            replacement.replace(path)
            return files

        with patch("lncrawl.server.api.jobs.completed_files", side_effect=validate_then_replace):
            response = self.client.get(f"/api/job/{job.id}/volume-artifacts.zip")
        self.assertEqual(response.status_code, 409)

    def test_zip_rejects_deletion_during_archive_write(self):
        job = self.completed_volume_export()
        original_write = ZipFile.write

        def delete_then_write(archive, file, name):
            Path(file).unlink()
            return original_write(archive, file, name)

        with patch.object(ZipFile, "write", delete_then_write):
            response = self.client.get(f"/api/job/{job.id}/volume-artifacts.zip")
        self.assertEqual(response.status_code, 409)

    def test_zip_rejects_replacement_during_archive_write(self):
        job = self.completed_volume_export()
        original_write = ZipFile.write

        def write_then_replace(archive, file, name):
            original_write(archive, file, name)
            path = Path(file)
            before = path.stat()
            path.write_bytes(b"changed")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))

        with patch.object(ZipFile, "write", write_then_replace):
            response = self.client.get(f"/api/job/{job.id}/volume-artifacts.zip")
        self.assertEqual(response.status_code, 409)

    def test_reuses_only_unchanged_complete_all_volume_requests(self):
        first = self.request(all_volumes=True)
        self.assertIn("volume_input_fingerprint", first.extra)
        self.assertTrue(ArtifactBatchHandler(first).process())
        for child in ctx.jobs.get_children(first.id):
            self.assertTrue(ArtifactHandler(child).process())
        self.assertEqual(self.request(all_volumes=True).id, first.id)
        # Another account cannot adopt the first account's completed job.
        other = User(email="second@example.invalid", password="unused")
        with ctx.db.session() as session:
            session.add(other)
            session.commit()
        self.assertNotEqual(
            ctx.jobs.make_many_artifacts(
                other, self.novel.id, OutputFormat.epub, all_volumes=True
            ).id,
            first.id,
        )
        self.assertNotEqual(self.request(all_volumes=True, reuse_completed=False).id, first.id)
        self.assertNotEqual(self.request(volumes=[0, 2]).id, first.id)
        with ctx.db.session() as session:
            artifacts = list(session.exec(select(Artifact)).all())
        path = ctx.files.resolve(artifacts[0].output_file)
        # Same-length replacement is not the cached artifact either.
        original = path.read_bytes()
        path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        self.assertNotEqual(self.request(all_volumes=True).id, first.id)
        path.unlink()
        self.assertNotEqual(self.request(all_volumes=True).id, first.id)
        # Recreate from the now-current data. Changing even a chapter with the same
        # title must invalidate the cache; a new request is not processed here.
        second = self.request(all_volumes=True)
        self.assertTrue(ArtifactBatchHandler(second).process())
        for child in ctx.jobs.get_children(second.id):
            self.assertTrue(ArtifactHandler(child).process())
        self.assertEqual(self.request(all_volumes=True).id, second.id)
        with ctx.db.session() as session:
            chapter = session.exec(
                select(Chapter).where(Chapter.novel_id == self.novel.id, Chapter.serial == 7)
            ).one()
        ctx.files.save_text(chapter.content_file, "<p>Changed content for chapter seven.</p>")
        self.assertNotEqual(self.request(all_volumes=True).id, second.id)

    def test_legacy_and_conflicting_scope(self):
        whole = self.request()
        volume = self.request(volume=0)
        self.assertNotIn("volume_serials", whole.extra)
        self.assertIsNone(whole.extra["volume"])
        self.assertEqual(volume.extra["volume"], 0)
        for parent in (whole, volume):
            self.assertTrue(ArtifactBatchHandler(parent).process())
            children = ctx.jobs.get_children(parent.id)
            self.assertEqual(len(children), 1)
            self.assertEqual(children[0].extra["volume"], parent.extra["volume"])
            self.assertTrue(ArtifactHandler(children[0]).process())
            self.assertEqual(ctx.jobs.get(parent.id).status, JobStatus.SUCCESS)
        with ctx.db.session() as session:
            artifacts = list(session.exec(select(Artifact)).all())
        self.assertEqual({artifact.volume for artifact in artifacts}, {None, 0})
        with self.assertRaises(ValidationError):
            MakeArtifactsRequest(
                novel_id=self.novel.id, formats=[OutputFormat.epub], volume=0, all_volumes=True
            )

    def test_selected_volumes_and_invalid_selection(self):
        job = self.request(volumes=[2, 0, 2])
        self.assertEqual(job.extra["volume_serials"], [0, 2])
        only = self.request(volumes=[2])
        self.assertEqual(only.extra["volume_serials"], [2])
        with self.assertRaises(type(ServerErrors.no_artifacts_to_create)):
            ctx.jobs.make_many_artifacts(
                self.user, self.novel.id, OutputFormat.epub, volumes=[2, 5]
            )
        with self.assertRaises(ValidationError):
            MakeArtifactsRequest(
                novel_id=self.novel.id,
                formats=[OutputFormat.epub],
                volumes=[],
            )
        with self.assertRaises(ValidationError):
            MakeArtifactsRequest(
                novel_id=self.novel.id,
                formats=[OutputFormat.epub],
                volumes=[2],
                all_volumes=True,
            )

    def test_empty_scope_rejected(self):
        with self.assertRaises(type(ServerErrors.no_artifacts_to_create)):
            ctx.jobs.make_many_artifacts(
                self.user, self.empty_novel.id, OutputFormat.epub, all_volumes=True
            )

    def test_resume_and_format_dependency_per_volume(self):
        job = self.request(all_volumes=True, formats=[OutputFormat.pdf.value])
        interrupted = ArtifactBatchHandler(job)
        interrupted._set_running()
        first = ctx.jobs.make_artifact(
            self.user, self.novel.id, OutputFormat.epub, parent_id=job.id, volume=0
        )
        resumed = ArtifactBatchHandler(ctx.jobs.get(job.id))
        self.assertTrue(resumed.process())
        children = ctx.jobs.get_children(job.id)
        by_key = {(child.extra["volume"], child.extra["format"]): child for child in children}
        self.assertEqual(len(children), 4)
        self.assertEqual(len(by_key), 4)
        self.assertEqual(by_key[(0, OutputFormat.epub)].id, first.id)
        for volume in (0, 2):
            self.assertEqual(
                by_key[(volume, OutputFormat.pdf)].depends_on,
                by_key[(volume, OutputFormat.epub)].id,
            )

    def test_cancel_before_scheduling(self):
        job = self.request(all_volumes=True)
        signal = Event()
        signal.set()
        ArtifactBatchHandler(job, signal).process()
        self.assertEqual(ctx.jobs.get_children(job.id), [])


if __name__ == "__main__":
    unittest.main()
