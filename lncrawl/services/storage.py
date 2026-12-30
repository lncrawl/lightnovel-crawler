from collections.abc import Callable
import heapq
import logging
import os
from pathlib import Path
import shutil
from threading import Lock, Thread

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
    StorageUser,
)
from ..utils.time_utils import current_timestamp
from .scrubber import TASKS, CleanupTask

logger = logging.getLogger(__name__)

_KINDS = ("chapters", "images", "artifacts")
_LARGEST = 100
_TOP_USERS = 20


def _tree_size(folder: str, seen: set[tuple[int, int]], links: bool = False) -> int:
    """Bytes of the files under *folder*. A file with several names counts once per *seen*.

    *links* tells that the folder may hold such files.
    """
    total = 0
    stack = [folder]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    # Chapters that show the same picture share one file (`ChapterImageService.reuse`).
                    # On Windows a folder listing does not tell, so each file is asked.
                    if links and os.name == "nt":
                        stat = os.stat(entry.path, follow_symlinks=False)
                    else:
                        stat = entry.stat(follow_symlinks=False)
                    if stat.st_nlink > 1 and stat.st_ino:
                        key = (stat.st_dev, stat.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                    total += stat.st_size
        except OSError:
            logger.debug(f"Could not read {folder}", exc_info=True)
    return total


def _novel_size(folder: os.DirEntry[str]) -> StorageNovel:
    item = StorageNovel(id=folder.name)
    seen: set[tuple[int, int]] = set()
    try:
        with os.scandir(folder.path) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    item.other += entry.stat(follow_symlinks=False).st_size
                elif entry.name in _KINDS:
                    size = _tree_size(entry.path, seen, links=entry.name == "images")
                    setattr(item, entry.name, size)
                else:
                    item.other += _tree_size(entry.path, seen)
    except OSError:
        logger.debug(f"Could not read {folder.path}", exc_info=True)
    item.total = item.chapters + item.images + item.artifacts + item.other
    return item


def _folder_names(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    with os.scandir(root) as entries:
        return [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]


class StorageService:
    def __init__(self) -> None:
        self._lock = Lock()
        self._measuring = False
        self._cleaning = False
        self._measure: StorageMeasure | None = None
        self._cleaned: dict[str, StorageCleanupRun] = {}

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
            cleaning=self._cleaning,
            measure=self._measure,
        )

    def measure(self) -> bool:
        """Start to measure the novel folders, unless that is going on. Tells whether it started.

        It looks at every file, which takes minutes on a big folder, so it has a thread.
        """
        return self._start("_measuring", self._run_measure, "StorageMeasure")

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
            for task in TASKS
        ]

    def scrub(self, key: str | None = None) -> bool:
        """Start one task of the cleanup, or all, unless one is going on. Tells whether it started."""
        tasks = [task for task in TASKS if key is None or task.key == key]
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

    def _start(self, flag: str, run: Callable[[], None], name: str) -> bool:
        with self._lock:
            if getattr(self, flag):
                return False
            setattr(self, flag, True)

        def work() -> None:
            try:
                run()
            except Exception:
                logger.error(f"{name} failed", exc_info=True)
            finally:
                setattr(self, flag, False)

        Thread(target=work, name=name, daemon=True).start()
        return True

    def _run_measure(self) -> None:
        root = ctx.files.resolve("novels")
        items: list[StorageNovel] = []
        if root.is_dir():
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        items.append(_novel_size(entry))

        largest = heapq.nlargest(_LARGEST, items, key=lambda item: item.total)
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

        self._measure = StorageMeasure(
            measured_at=current_timestamp(),
            novels=len(items),
            chapters=sum(item.chapters for item in items),
            images=sum(item.images for item in items),
            artifacts=sum(item.artifacts for item in items),
            other=sum(item.other for item in items),
            total=sum(item.total for item in items),
            largest=largest,
        )
        logger.info(f"Measured {len(items)} novel folders")

    # ------------------------------------------------------------
    # Freeing space
    # ------------------------------------------------------------

    def delete_artifacts(self, novel_id: str) -> int:
        """Delete the e-book files of a novel. Returns how many were recorded."""
        folder = self._folder(novel_id, "artifacts")
        shutil.rmtree(folder, ignore_errors=True)
        with ctx.db.session() as sess:
            ids = sess.exec(sq.select(Artifact.id).where(Artifact.novel_id == novel_id)).all()
            sess.exec(sq.delete(Artifact).where(sq.col(Artifact.novel_id) == novel_id))
            sess.commit()
        self._forget(novel_id, "artifacts")
        return len(ids)

    def delete_images(self, novel_id: str) -> int:
        """Delete the picture files of a novel. Returns how many pictures it has.

        Their rows stay, so the pictures are known and can be fetched again.
        """
        folder = self._folder(novel_id, "images")
        shutil.rmtree(folder, ignore_errors=True)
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
        deleted = 0
        for name in self.stray_folders():
            try:
                self._delete_folder(name)
                deleted += 1
            except Exception:  # such as a file that is open on Windows
                logger.warning(f"Could not delete the folder {name}", exc_info=True)
        return deleted

    def delete_folder(self, name: str) -> None:
        """Delete one folder that belongs to no novel."""
        # Compared with what is there, since the name comes from a request
        if name not in _folder_names(ctx.files.resolve("novels")):
            raise ServerErrors.no_such_file
        self._delete_folder(name)

    def _delete_folder(self, name: str) -> None:
        with ctx.db.session() as sess:
            if sess.get(Novel, name):
                raise ServerErrors.forbidden.with_extra("The folder belongs to a novel")

        folder = ctx.files.resolve("novels") / name
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            raise ServerErrors.server_error.with_extra("Some files could not be deleted")
        with ctx.db.session() as sess:
            sess.exec(sq.delete(Artifact).where(sq.col(Artifact.novel_id) == name))
            sess.commit()

        measure = self._measure
        if measure and any(item.id == name for item in measure.largest):
            for kind in (*_KINDS, "other"):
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
