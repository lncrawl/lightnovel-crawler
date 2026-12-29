"""Bring in what version 3 of the app saved on disk.

It kept a folder for each novel, `<output>/<site>/<novel>`, holding:

- `meta.json`, with the novel, its volumes and its chapter list
- `json/00001.json`, or `json/Volume 01/00001.json`, a chapter with its text
- `images/<name>`, the pictures of the chapters
- `cover.jpg`

Nothing here goes online, so a novel of a site that has closed since is brought in as well.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
from typing import Any

from scraper import extract_host

from ..context import ctx
from ..core.crawler import Crawler
from ..core.models import Chapter as CrawlerChapter, Novel as CrawlerNovel, Volume as CrawlerVolume
from ..dao import Chapter, ChapterImage, Novel
from ..utils.safe_html import safe_html

logger = logging.getLogger(__name__)

META_FILE = "meta.json"

# What version 3 wrote in place of a chapter it could not download.
_FAILED_BODY = "<p><i>Failed to download chapter body</i></p>"
# It put the title above the text and a link to the page below it. Both are added again when a
# book is made, so they would be there twice.
_TITLE = re.compile(r"^\s*<h1>.*?</h1>", re.DOTALL)
_SOURCE_NOTICE = re.compile(r"<br>\s*<p><small>Source: <a href=[^>]*>.*?</a></small></p>\s*$")


@dataclass
class ImportResult:
    folder: Path
    title: str = ""
    url: str = ""
    is_new: bool = False
    chapters: int = 0
    imported: int = 0
    images: int = 0
    #: Why nothing was done, where that is so.
    skipped: str = ""
    notes: list[str] = field(default_factory=list)


class _Format:
    """Stands in for a crawler in `Crawler.format_novel`, which reads these two and nothing else."""

    version = None
    chapters_per_volume = Crawler.chapters_per_volume


def find_novel_folders(root: Path) -> list[Path]:
    """Every folder under *root* that holds a novel, and *root* itself if it is one."""
    return sorted({file.parent for file in root.rglob(META_FILE)})


def import_folder(folder: Path) -> ImportResult:
    """Bring in one novel folder. A novel that is here already only gets the text it lacks."""
    result = ImportResult(folder=folder)
    try:
        saved = json.loads((folder / META_FILE).read_text(encoding="utf-8")).get("novel") or {}
        model = _read_novel(saved)
    except Exception as e:
        result.skipped = f"meta.json cannot be read: {e}"
        return result
    result.title, result.url = model.title, model.url
    if not model.url.startswith("http") or not model.title:
        result.skipped = "meta.json has no address or title of a novel"
        return result
    if not model.chapters:
        result.skipped = "meta.json lists no chapters"
        return result

    # Version 3 numbered chapters as the source did, and these become 1, 2, 3 and so on.
    old_ids = [chapter.id for chapter in sorted(model.chapters, key=lambda c: c.id)]
    Crawler.format_novel(_Format(), model)  # type: ignore[arg-type]
    old_id_of = {
        chapter.id: old_id for chapter, old_id in zip(model.chapters, old_ids, strict=True)
    }

    novel = ctx.novels.find_by_url(model.url)
    result.is_new = novel is None
    if novel is None:
        novel = _create_novel(model)
        ctx.tags.set_novel_tags(novel.id, novel.tags)
        ctx.volumes.sync(novel.id, model.volumes)
        ctx.chapters.sync(novel.id, model.chapters)
        ctx.recommendations.index_add(novel.id, novel.title)
        cover = folder / "cover.jpg"
        if cover.is_file():
            _copy(cover, ctx.files.resolve(novel.cover_file))

    files = _chapter_files(folder)
    address_of = {chapter.id: chapter.url for chapter in model.chapters}
    result.chapters = len(model.chapters)

    with ctx.chapters.holding(novel.id):
        for chapter in ctx.chapters.list(novel_id=novel.id):
            # A novel that was refreshed since may count its chapters differently, so the number
            # is trusted only where the address is the same too.
            if chapter.is_available or address_of.get(chapter.serial) != chapter.url:
                continue
            file = files.get(old_id_of.get(chapter.serial, -1))
            if not file:
                continue
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
            except Exception as e:
                result.notes.append(f"{file.name} cannot be read: {e}")
                continue
            body = _clean_body(saved.get("body"))
            if not body:
                continue
            body, images = _move_images(folder, chapter, body, saved.get("images"))
            ctx.files.save_text(chapter.content_file, body)
            if images:
                ctx.images.sync(chapter, {id: url for id, (url, _) in images.items()})
                result.images += _copy_images(images)
            chapter.is_done = True
            with ctx.db.session() as sess:
                sess.merge(chapter)
                sess.commit()
            result.imported += 1

    ctx.files.utime(f"novels/{novel.id}")
    return result


def import_library(root: Path) -> Iterator[ImportResult]:
    for folder in find_novel_folders(root):
        try:
            yield import_folder(folder)
        except Exception as e:
            logger.exception(f"Failed to import {folder}")
            yield ImportResult(folder=folder, skipped=f"failed: {e}")


def _read_novel(saved: dict[str, Any]) -> CrawlerNovel:
    authors = saved.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    return CrawlerNovel(
        url=str(saved.get("url") or "").strip(),
        title=str(saved.get("title") or "").strip(),
        cover_url=str(saved.get("cover_url") or ""),
        author=", ".join(str(a).strip() for a in authors if a),
        synopsis=safe_html(str(saved.get("synopsis") or ""), images=False),
        tags=[str(tag) for tag in saved.get("tags") or []],
        language=saved.get("language") or None,
        is_rtl=bool(saved.get("is_rtl")),
        volumes=[
            CrawlerVolume(id=int(v["id"]), title=str(v.get("title") or ""))
            for v in saved.get("volumes") or []
        ],
        chapters=[
            CrawlerChapter(
                id=int(c["id"]),
                url=str(c.get("url") or ""),
                title=str(c.get("title") or ""),
                volume=c.get("volume"),
            )
            for c in saved.get("chapters") or []
            if str(c.get("url") or "").startswith("http")
        ],
    )


def _create_novel(model: CrawlerNovel) -> Novel:
    novel = Novel(
        url=model.url,
        title=model.title,
        domain=extract_host(model.url),
        authors=model.author or None,
        cover_url=model.cover_url or None,
        synopsis=model.synopsis or None,
        tags=model.tags,
        rtl=bool(model.is_rtl),
        # The column holds a two-letter code, and version 3 let a source write anything.
        language=model.language if model.language and len(model.language) == 2 else None,
        volume_count=len(model.volumes),
        chapter_count=len(model.chapters),
    )
    with ctx.db.session() as sess:
        sess.add(novel)
        sess.commit()
        sess.refresh(novel)
    return novel


def _chapter_files(folder: Path) -> dict[int, Path]:
    """The saved chapters by their old number, from `json/` and its volume folders."""
    files: dict[int, Path] = {}
    for file in (folder / "json").rglob("*.json"):
        if file.stem.isdigit():
            files.setdefault(int(file.stem), file)
    return files


def _clean_body(body: Any) -> str:
    if not isinstance(body, str):
        return ""
    body = _SOURCE_NOTICE.sub("", _TITLE.sub("", body, count=1)).strip()
    return "" if not body or body == _FAILED_BODY else body


def _move_images(
    folder: Path,
    chapter: Chapter,
    body: str,
    saved: Any,
) -> tuple[str, dict[str, tuple[str, Path]]]:
    """Point the pictures in *body* at the names this version gives them.

    Returns the text, and the address and the old file of each picture by its new id.
    """
    images: dict[str, tuple[str, Path]] = {}
    if not isinstance(saved, dict):
        return body, images
    for name, url in saved.items():
        old = f'"images/{name}"'
        if not isinstance(url, str) or old not in body:
            continue
        # The same id that `Crawler._extract_images` gives a picture.
        image_id = hashlib.md5(str([chapter.url, url]).encode()).hexdigest()
        body = body.replace(old, f'"images/{image_id}.jpg"').replace(
            f'alt="{name}"', f'alt="{image_id}"'
        )
        images[image_id] = (url, folder / "images" / name)
    return body, images


def _copy_images(images: dict[str, tuple[str, Path]]) -> int:
    copied = 0
    for image_id, (_, file) in images.items():
        if not file.is_file():
            continue
        with ctx.db.session() as sess:
            image = sess.get(ChapterImage, image_id)
            if not image:
                continue
            # It is there already when another chapter has the same picture.
            if not image.is_available:
                _copy(file, ctx.files.resolve(image.image_file))
            image.is_done = True
            sess.add(image)
            sess.commit()
        copied += 1
    return copied


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
