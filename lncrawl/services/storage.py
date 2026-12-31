from collections.abc import Callable
from dataclasses import asdict
import logging
import os
from pathlib import Path
import shutil
from threading import Event, Lock, Thread
from typing import TypeVar

from pydantic import TypeAdapter
import sqlmodel as sq

from ..context import ctx
from ..dao import Artifact, ChapterImage, Novel, User
from ..exceptions import ServerErrors
from ..server.models.storage import (
    StorageCleanup,
    StorageCleanupRun,
    StorageMeasure,
    StorageNovel,
    StorageOverview,
    StorageProgress,
    StorageUser,
)
from ..utils.folder_worker import Measured, Stopped, measure_folders, run_apart
from ..utils.time_utils import current_timestamp
from .scrubber import CleanupTask, cleanup_tasks

logger = logging.getLogger(__name__)

_LARGEST = 100
_TOP_USERS = 20
_DELETE_AT_ONCE = 100

# Kept in the data folder, so that a restart does not lose them
_MEASURE_FILE = "storage-measure.json"
_CLEANUP_FILE = "storage-cleanup.json"
_MEASURE = TypeAdapter(StorageMeasure)
_CLEANUP = TypeAdapter(dict[str, StorageCleanupRun])

T = TypeVar("T")


def _load(name: str, kind: TypeAdapter[T]) -> T | None:
    try:
        return kind.validate_json(ctx.files.resolve(name).read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning(f"Could not read {name}", exc_info=True)
        return None


def _folder_names(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    with os.scandir(root) as entries:
        return [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]


class StorageService:
    def __init__(self) -> None:
        self._lock = Lock()
        self._file_lock = Lock()
        self._measuring = False
        self._cleaning = False
        self._stop = Event()  # for the measurement
        self._threads: dict[str, Thread] = {}
        self._measure = _load(_MEASURE_FILE, _MEASURE)
        self._progress: StorageProgress | None = None
        self._cleaned = _load(_CLEANUP_FILE, _CLEANUP) or {}

    # ------------------------------------------------------------
    # Numbers
    # ------------------------------------------------------------

    def overview(self) -> StorageOverview:
        """What is known without looking at the files."""
        disk = shutil.disk_usage(ctx.config.app.app_dir)
        with ctx.db.session() as sess:
            count, size = sess.exec(
                sq.select(
                    sq.func.count(),
                    sq.func.coalesce(sq.func.sum(Artifact.file_size), 0),
                ).select_from(Artifact)
            ).one()
            total = sq.func.sum(Artifact.file_size)
            rows = sess.exec(
                sq.select(User, sq.func.count(), total)
                .join(Artifact, sq.col(Artifact.user_id) == User.id)
                .group_by(sq.col(User.id))
                .order_by(total.desc())
                .limit(_TOP_USERS)
            ).all()
        return StorageOverview(
            disk_total=disk.total,
            disk_used=disk.used,
            disk_free=disk.free,
            artifact_count=count,
            artifact_size=int(size),
            by_user=[
                StorageUser(
                    id=user.id,
                    name=user.name,
                    email=user.email,
                    artifacts=made,
                    size=int(size or 0),
                )
                for user, made, size in rows
            ],
            measuring=self._measuring,
            progress=self._progress,
            cleaning=self._cleaning,
            measure=self._measure,
        )

    def measure(self) -> bool:
        """Start to measure the novel folders, unless that is going on. Tells whether it started.

        It looks at every file, which takes a while on a big folder. A process of its own does
        that, and a thread waits for it.
        """
        return self._start("_measuring", self._run_measure, "StorageMeasure", self._stop)

    def stop_measure(self) -> bool:
        """Stop the measurement that is going on, and keep the last one. Tells whether it did."""
        with self._lock:
            if not self._measuring:
                return False
            self._stop.set()
        # It ends in a moment, and whoever asked then sees that it did
        self._threads["_measuring"].join(5)
        return True

    def cleanup(self) -> list[StorageCleanup]:
        """What the cleanup does, how much it would take now, and how each part went last."""
        return [
            StorageCleanup(
                key=task.key,
                title=task.title,
                description=task.description,
                count=task.count(),
                last_run=self._cleaned.get(task.key),
            )
            for task in cleanup_tasks()
        ]

    def scrub(self, key: str | None = None) -> bool:
        """Start one task of the cleanup, or all, unless one is going on. Tells whether it started."""
        tasks = [task for task in cleanup_tasks() if key is None or task.key == key]
        return self._start("_cleaning", lambda: self._run_scrub(tasks), "StorageCleanup")

    def _run_scrub(self, tasks: list[CleanupTask]) -> None:
        for task in tasks:
            count, failed = 0, False
            try:
                count = task.run()
                logger.info(f"{task.title}: {count}")
            except Exception:  # the others can still run
                failed = True
                logger.error(f"{task.title} failed", exc_info=True)
            self._cleaned[task.key] = StorageCleanupRun(
                at=current_timestamp(), count=count, failed=failed
            )
            self._save(_CLEANUP_FILE, lambda: _CLEANUP.dump_json(self._cleaned))

    def _start(
        self, flag: str, run: Callable[[], None], name: str, stop: Event | None = None
    ) -> bool:
        def work() -> None:
            try:
                run()
            except Stopped as e:
                logger.warning(f"{name} was stopped: {e}")
            except Exception:
                logger.error(f"{name} failed", exc_info=True)
            finally:
                setattr(self, flag, False)

        with self._lock:
            if getattr(self, flag):
                return False
            setattr(self, flag, True)
            if stop:
                stop.clear()
            thread = self._threads[flag] = Thread(target=work, name=name, daemon=True)
            thread.start()
        return True

    def _run_measure(self) -> None:
        try:
            root = str(ctx.files.resolve("novels"))
            measure = self._measure
            for measured in run_apart(measure_folders, root, _LARGEST, stop=self._stop):
                measure = self._describe(measured)
                self._progress = StorageProgress(
                    done=measured.count, total=measured.total, measure=measure
                )
            # Only now, so that the last one is kept when this one does not get to its end
            self._measure = measure
        finally:
            self._progress = None
        self._save_measure()
        logger.info(f"Measured {measure.novels if measure else 0} novel folders")

    def _describe(self, measured: Measured) -> StorageMeasure:
        largest = [StorageNovel(**asdict(item)) for item in measured.largest]
        with ctx.db.session() as sess:
            titles = dict(
                sess.exec(
                    sq.select(Novel.id, Novel.title).where(
                        sq.col(Novel.id).in_([item.id for item in largest])
                    )
                ).all()
            )
        for item in largest:
            item.title = titles.get(item.id)

        return StorageMeasure(
            measured_at=current_timestamp(),
            novels=measured.count,
            chapters=measured.size.chapters,
            images=measured.size.images,
            artifacts=measured.size.artifacts,
            other=measured.size.other,
            total=measured.size.total,
            largest=largest,
        )

    def _save_measure(self) -> None:
        measure = self._measure
        if measure:
            self._save(_MEASURE_FILE, lambda: _MEASURE.dump_json(self._measure or measure))

    def _save(self, name: str, content: Callable[[], bytes]) -> None:
        with self._file_lock:
            try:
                # Made here, so that the last one to save has the latest
                ctx.files.save(name, content())
            except OSError:  # it is still there until the server stops
                logger.warning(f"Could not save {name}", exc_info=True)

    # ------------------------------------------------------------
    # Freeing space
    # ------------------------------------------------------------

    def delete_artifacts(self, novel_id: str) -> int:
        """Delete the e-book files of a novel. Returns how many were recorded."""
        ctx.files.remove_folders(self._folder(novel_id, "artifacts"))
        with ctx.db.session() as sess:
            ids = sess.exec(sq.select(Artifact.id).where(Artifact.novel_id == novel_id)).all()
            sess.exec(sq.delete(Artifact).where(sq.col(Artifact.novel_id) == novel_id))
            sess.commit()
        self._forget(novel_id, "artifacts")
        self._save_measure()
        return len(ids)

    def delete_images(self, novel_id: str) -> int:
        """Delete the picture files of a novel. Returns how many pictures it has.

        Their rows stay, so the pictures are known and can be fetched again.
        """
        ctx.files.remove_folders(self._folder(novel_id, "images"))
        with ctx.db.session() as sess:
            ids = sess.exec(
                sq.select(ChapterImage.id).where(ChapterImage.novel_id == novel_id)
            ).all()
            sess.exec(
                sq.update(ChapterImage)
                .where(sq.col(ChapterImage.novel_id) == novel_id)
                .values(is_done=False, updated_at=ChapterImage.updated_at)
            )
            sess.commit()
        self._forget(novel_id, "images")
        self._save_measure()
        return len(ids)

    def stray_folders(self) -> list[str]:
        """The folders that belong to no novel, such as those left behind by deleted novels."""
        # The folders first: a novel added meanwhile then has its row before it is looked for
        names = _folder_names(ctx.files.resolve("novels"))
        if not names:
            return []
        with ctx.db.session() as sess:
            known = set(sess.exec(sq.select(Novel.id)).all())
        return [name for name in names if name not in known]

    def delete_stray_folders(self) -> int:
        """Delete every folder that belongs to no novel. Returns how many are gone."""
        names = self.stray_folders()
        deleted = 0
        for start in range(0, len(names), _DELETE_AT_ONCE):
            group = names[start : start + _DELETE_AT_ONCE]
            try:
                deleted += self._delete_folders(group)
            except Exception:  # the others can still go
                logger.warning(f"Could not delete {len(group)} folders", exc_info=True)
        return deleted

    def delete_folder(self, name: str) -> None:
        """Delete one folder that belongs to no novel."""
        # Compared with what is there, since the name comes from a request
        if name not in _folder_names(ctx.files.resolve("novels")):
            raise ServerErrors.no_such_file
        with ctx.db.session() as sess:
            if sess.get(Novel, name):
                raise ServerErrors.forbidden.with_extra("The folder belongs to a novel")
        if not self._delete_folders([name]):
            raise ServerErrors.server_error.with_extra("Some files could not be deleted")

    def _delete_folders(self, names: list[str]) -> int:
        """Delete those of the folders that belong to no novel. Returns how many are gone."""
        with ctx.db.session() as sess:
            owned = set(sess.exec(sq.select(Novel.id).where(sq.col(Novel.id).in_(names))).all())
        root = ctx.files.resolve("novels")
        folders = {name: root / name for name in names if name not in owned}
        ctx.files.remove_folders(*folders.values())

        gone: list[str] = []
        for name, folder in folders.items():
            if folder.exists():  # such as one with a file that is open on Windows
                logger.warning(f"Could not delete the folder {name}")
            else:
                gone.append(name)
        with ctx.db.session() as sess:
            sess.exec(sq.delete(Artifact).where(sq.col(Artifact.novel_id).in_(gone)))
            sess.commit()
        for name in gone:
            self._forget_folder(name)
        self._save_measure()
        return len(gone)

    def _forget_folder(self, name: str) -> None:
        measure = self._measure
        if measure and any(item.id == name for item in measure.largest):
            for kind in ("chapters", "images", "artifacts", "other"):
                self._forget(name, kind)
            measure.largest = [item for item in measure.largest if item.id != name]
            measure.novels -= 1

    def _folder(self, novel_id: str, kind: str) -> Path:
        # Only the folder of a novel that exists, since the name comes from a request
        with ctx.db.session() as sess:
            if not sess.get(Novel, novel_id):
                raise ServerErrors.no_such_novel
        return ctx.files.resolve(f"novels/{novel_id}/{kind}")

    def _forget(self, novel_id: str, kind: str) -> None:
        """Take what was deleted out of the last measurement, so that it need not be made again."""
        measure = self._measure
        if not measure:
            return
        for item in measure.largest:
            if item.id == novel_id:
                freed = getattr(item, kind)
                setattr(item, kind, 0)
                item.total -= freed
                setattr(measure, kind, getattr(measure, kind) - freed)
                measure.total -= freed
