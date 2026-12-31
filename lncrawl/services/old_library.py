"""Bring in what version 3 of the app saved on disk.

It kept a folder for each novel, `<output>/<site>/<novel>`, holding:

- `meta.json`, with the novel, its volumes and its chapter list
- `json/00001.json`, or `json/Volume 01/00001.json`, a chapter with its text
- `images/<name>`, the pictures of the chapters
- `cover.jpg`

Nothing here goes online, so a novel of a site that has closed since is brought in as well.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import shutil
from typing import Any

from pydantic import HttpUrl
from scraper import extract_host

from ..context import ctx
from ..dao import Chapter, ChapterImage, Novel, Volume
from ..utils.safe_html import safe_html
from ..utils.text_tools import format_title, normalize

logger = logging.getLogger(__name__)

META_FILE = "meta.json"

# How many chapters go into a volume where meta.json names none.
_CHAPTERS_PER_VOLUME = 100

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


def find_novel_folders(root: Path) -> list[Path]:
    """Every folder under *root* that holds a novel, and *root* itself if it is one."""
    return sorted({file.parent for file in root.rglob(META_FILE)})


def import_folder(folder: Path) -> ImportResult:
    """Bring in one novel folder. A novel that is here already only gets the text it lacks."""
    result = ImportResult(folder=folder)
    try:
        meta = json.loads((folder / META_FILE).read_text(encoding="utf-8")).get("novel") or {}
        meta = _read_novel(meta)
    except Exception as e:
        result.skipped = f"meta.json cannot be read: {e}"
        return result
    result.title, result.url = meta["title"], meta["url"]
    if not meta["url"].startswith("http") or not meta["title"]:
        result.skipped = "meta.json has no address or title of a novel"
        return result
    if not meta["chapters"]:
        result.skipped = "meta.json lists no chapters"
        return result

    novel = ctx.novels.find_by_url(meta["url"])
    result.is_new = novel is None
    if novel is None:
        novel = _create_novel(meta)
        ctx.tags.set_novel_tags(novel.id, novel.tags)
        ctx.recommendations.index_add(novel.id, novel.title)
        cover = folder / "cover.jpg"
        if cover.is_file():
            _copy(cover, ctx.files.resolve(novel.cover_file))

    files = _chapter_files(folder)
    listed = {chapter["serial"]: chapter for chapter in meta["chapters"]}
    result.chapters = len(listed)

    with ctx.chapters.holding(novel.id):
        for chapter in ctx.chapters.list(novel_id=novel.id):
            # A novel that was refreshed since may count its chapters differently, so the number
            # is trusted only where the address is the same too.
            old = listed.get(chapter.serial)
            if chapter.is_available or not old or old["url"] != chapter.url:
                continue
            file = files.get(old["old_id"])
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


def _read_novel(saved: dict[str, Any]) -> dict[str, Any]:
    """What meta.json says of a novel, cleaned and numbered as this version stores it.

    In plain values, and not in the models of the crawler: those change with `sourcelib`, and
    what version 3 wrote does not.
    """
    authors = saved.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    # Some sites gave several names in one text.
    names = ",".join(str(name) for name in authors if name).split(",")
    tags = dict.fromkeys(str(tag) for tag in saved.get("tags") or [])

    volumes = [
        {"old_id": int(v["id"]), "title": format_title(v.get("title"))}
        for v in saved.get("volumes") or []
    ]
    chapters = [
        {
            "old_id": int(c["id"]),
            "url": HttpUrl(c["url"]).encoded_string(),
            "title": format_title(c.get("title")),
            "volume": c.get("volume"),
        }
        for c in saved.get("chapters") or []
        if str(c.get("url") or "").startswith("http")
    ]
    _number(volumes, chapters)

    return {
        "url": str(saved.get("url") or "").strip(),
        "title": format_title(saved.get("title") or ""),
        "authors": ", ".join(filter(None, map(format_title, names))),
        "cover_url": str(saved.get("cover_url") or ""),
        "synopsis": safe_html(str(saved.get("synopsis") or ""), images=False).strip(),
        "tags": list(filter(None, map(normalize, tags))),
        "language": saved.get("language"),
        "rtl": bool(saved.get("is_rtl")),
        "volumes": volumes,
        "chapters": chapters,
    }


def _number(volumes: list[dict[str, Any]], chapters: list[dict[str, Any]]) -> None:
    """Count volumes and chapters as 1, 2, 3 and so on. Version 3 numbered them as the source did.

    A chapter whose volume is not listed goes by its position, or else into an extra volume.
    """
    volumes.sort(key=lambda v: v["old_id"])
    chapters.sort(key=lambda c: c["old_id"])
    if not volumes:
        count = math.ceil(len(chapters) / _CHAPTERS_PER_VOLUME)
        volumes += [{"old_id": n, "title": ""} for n in range(1, count + 1)]
    for serial, volume in enumerate(volumes, 1):
        volume["serial"] = serial
        volume["title"] = volume["title"] or f"Volume {serial}"

    serial_of = {volume["old_id"]: volume["serial"] for volume in volumes}
    extra = len(volumes) + 1
    for index, chapter in enumerate(chapters):
        by_position = 1 + index // _CHAPTERS_PER_VOLUME
        chapter["serial"] = index + 1
        chapter["title"] = chapter["title"] or f"Chapter {index + 1}"
        chapter["volume"] = serial_of.get(chapter["volume"]) or serial_of.get(by_position, extra)
    if any(chapter["volume"] == extra for chapter in chapters):
        volumes.append({"serial": extra, "title": "Unknown"})


def _create_novel(meta: dict[str, Any]) -> Novel:
    """Store the novel with its volumes and chapters, all of it or nothing."""
    language = meta["language"]
    novel = Novel(
        url=meta["url"],
        title=meta["title"],
        domain=extract_host(meta["url"]),
        authors=meta["authors"] or None,
        cover_url=meta["cover_url"] or None,
        synopsis=meta["synopsis"] or None,
        tags=meta["tags"],
        rtl=meta["rtl"],
        # The column holds a two-letter code, and version 3 let a source write anything.
        language=language if language and len(language) == 2 else None,
        volume_count=len(meta["volumes"]),
        chapter_count=len(meta["chapters"]),
    )
    counts = Counter(chapter["volume"] for chapter in meta["chapters"])
    volumes = {
        volume["serial"]: Volume(
            novel_id=novel.id,
            serial=volume["serial"],
            title=volume["title"],
            chapter_count=counts[volume["serial"]],
        )
        for volume in meta["volumes"]
    }
    chapters = [
        Chapter(
            novel_id=novel.id,
            volume_id=volumes[chapter["volume"]].id,
            serial=chapter["serial"],
            url=chapter["url"],
            title=chapter["title"],
        )
        for chapter in meta["chapters"]
    ]
    with ctx.db.session() as sess:
        # Each of them refers to the one before.
        for rows in ([novel], volumes.values(), chapters):
            sess.add_all(rows)
            sess.flush()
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
