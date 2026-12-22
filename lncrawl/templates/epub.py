"""Reusable EPUB ingestion template.

``EpubCrawler`` turns one or more EPUB archives into a normal novel: metadata
(title/author/language/synopsis/cover), volumes and spine documents as chapters.
It is deliberately tolerant of the many EPUB2/EPUB3 layouts found in the wild:

* container.xml -> rootfile -> OPF, with a scan-for-``*.opf`` fallback
* namespace-agnostic XML matching (local-name), plus an ``lxml`` recover parser
  for OPFs with undefined prefixes / sloppy XML
* EPUB3 ``properties="nav"`` navigation document, EPUB2 ``toc.ncx``, then the
  document's own ``<h1>``/``<h2>``/``<title>`` as title fallbacks
* relative hrefs with ``../``, ``%20``, fragments and mixed case
* front/back matter pruning without ever producing an empty chapter list
* inline images resolved back into the archive and routed through the normal
  image pipeline (``images/<md5>.jpg``), cover included

Chapters are addressed by a synthetic URL on the source's origin that carries
the archive URL and the zip entry path, so downloading bodies and images works
from a fresh crawler instance as well.
"""

import base64
import hashlib
from io import BytesIO
import logging
import os
from pathlib import Path
import posixpath
import re
import shutil
import tempfile
import threading
from typing import Any, Dict, Generator, List, Optional, Tuple, cast
from urllib.parse import parse_qs, quote, unquote, urlparse
import zipfile

from lxml import etree
from PIL import Image
from scraper import PageSoup

from ..core import Chapter, CrawlerTemplate, Novel, Volume
from ..exceptions import LNException
from ..utils.file_tools import atomic_write

logger = logging.getLogger(__name__)

# Per-entry decompression caps: EPUBs come from untrusted network sources, so a
# single zip member must never balloon into GBs (zip bomb / billion laughs).
MAX_EPUB_ENTRY_SIZE = 32 * 1024 * 1024
MAX_EPUB_COMPRESSION_RATIO = 1000

# DOCTYPE / ENTITY declarations are the entity-expansion attack vector.
_XML_ENTITY_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)

# Names / titles that mark front/back matter (skipped when they are not the
# only content).
_MATTER_NAME_RE = re.compile(
    r"(^|[-_/])(cover|title[-_]?page|titlepage|copyrights?|licen[cs]es?|colophon"
    r"|toc|nav|contents|about|advert\w*|imprint|half[-_]?title|dedicat\w*"
    r"|epigraph|front[-_]?matter|back[-_]?matter|also[-_]?by|praise)(\b|[-_.])",
    re.IGNORECASE,
)
_MATTER_STEM_RE = re.compile(
    r"(cover|titlepage|title[-_]?page|copyrights?|licen[cs]es?|colophon|toc"
    r"|tableofcontents|nav|contents|about|advert\w*|frontmatter|backmatter"
    r"|halftitle|dedication|epigraph|imprint|alsoby)",
    re.IGNORECASE,
)
_MATTER_TITLE_RE = re.compile(
    r"^\s*(cover( page)?|title\s*page|copyright(s)?( and credits)?|credits"
    r"|colophon|table of contents|contents|nav(igation)?|about( this book)?"
    r"|advertisement|color inserts?|front ?matter|back ?matter|also by"
    r"|imprint|dedication|epigraph)\b",
    re.IGNORECASE,
)

_CONTENT_MEDIA = ("application/xhtml+xml", "text/html")
_CONTENT_EXT = (".xhtml", ".html", ".htm")


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _safe_read(zf: zipfile.ZipFile, path: str) -> bytes:
    """Read a zip entry only after checking it cannot be a decompression bomb."""
    info = zf.getinfo(path)
    if info.file_size > MAX_EPUB_ENTRY_SIZE:
        raise ValueError(f"EPUB entry too large: {path} ({info.file_size} bytes)")
    if info.compress_size > 0 and (
        info.file_size / info.compress_size > MAX_EPUB_COMPRESSION_RATIO
    ):
        raise ValueError(f"EPUB entry compression ratio too high: {path}")
    return zf.read(path)


def _xml_root(data: bytes) -> Any:
    """Parse untrusted XML securely, tolerating sloppy documents.

    Any DOCTYPE/ENTITY declaration is rejected outright; parsing otherwise uses
    an lxml parser with entity resolution, network access, DTD loading and the
    huge-tree mode all off.
    """
    if _XML_ENTITY_RE.search(data):
        logger.debug("Rejected XML with DOCTYPE/ENTITY declarations")
        return None
    try:
        parser = etree.XMLParser(
            recover=True,
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
            dtd_validation=False,
            huge_tree=False,
        )
        root = etree.fromstring(data, parser=parser)
        return root if root is not None else None
    except Exception:
        return None


def _iter_local(root: Any, name: str) -> Generator[Any, None, None]:
    if root is None:
        return
    for el in root.iter():
        if _local_name(el.tag) == name:
            yield el


def _find_local(root: Any, name: str) -> Any:
    return next(_iter_local(root, name), None)


def _text(el: Any) -> str:
    if el is None:
        return ""
    return (el.text or "").strip()


def _normalize_zip_path(base_dir: str, href: str) -> str:
    """Resolve an EPUB href to a normalized zip entry path."""
    href = (href or "").strip()
    if not href:
        return ""
    href = href.split("#", 1)[0].split("?", 1)[0]
    href = unquote(href).replace("\\", "/")
    if href.startswith("/"):
        path = href.lstrip("/")
    else:
        path = posixpath.join(base_dir or "", href)
    return posixpath.normpath(path).lstrip("/")


class _Epub:
    """Parsed state of a single EPUB archive."""

    def __init__(self, key: str, path: str, zf: zipfile.ZipFile, archive_url: str) -> None:
        self.key = key
        self.path = path
        self.zip = zf
        self.archive_url = archive_url
        self.label = ""
        self.opf_path = ""
        self.opf_dir = ""
        self.manifest: Dict[str, Dict[str, str]] = {}
        self.media_by_path: Dict[str, str] = {}
        self.spine: List[Tuple[str, str]] = []
        self.metadata: Dict[str, Any] = {}
        self.nav_titles: Dict[str, str] = {}
        self.cover_id = ""
        self.cover_path: Optional[str] = None
        self.entries = set(zf.namelist())
        self.entries_lower: Dict[str, str] = {}
        for name in self.entries:
            self.entries_lower.setdefault(name.lower(), name)

    def find(self, path: str) -> Optional[str]:
        if not path:
            return None
        if path in self.entries:
            return path
        return self.entries_lower.get(path.lower())


class EpubCrawler(CrawlerTemplate):
    """Base class for sources that expose EPUB files."""

    is_template = True

    epub_url = ""
    _books: Dict[str, _Epub]
    _book_locks: Dict[str, threading.Lock]
    _book_locks_guard: threading.Lock
    _volume_urls_by_key: Dict[str, str]
    _epub_tmp: tempfile.TemporaryDirectory

    def initialize(self) -> None:
        self._init_state()

    def _init_state(self) -> None:
        if not hasattr(self, "_books"):
            self._books = {}
            self._book_locks = {}
            self._book_locks_guard = threading.Lock()
        if not hasattr(self, "_volume_urls_by_key"):
            self._volume_urls_by_key = {}
        if not hasattr(self, "_epub_tmp"):
            self._sweep_stale_epub_dirs()
            self._epub_tmp = tempfile.TemporaryDirectory(prefix=f"lncrawl-epub-{os.getpid()}-")

    @staticmethod
    def _sweep_stale_epub_dirs() -> None:
        root = tempfile.gettempdir()
        try:
            names = os.listdir(root)
        except OSError:
            return
        for name in names:
            if not name.startswith("lncrawl-epub-"):
                continue
            parts = name.split("-")
            if len(parts) < 4:
                continue
            try:
                pid = int(parts[2])
            except ValueError:
                continue
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)
            except (PermissionError, OSError):
                pass

    def close(self) -> None:
        for book in getattr(self, "_books", {}).values():
            try:
                book.zip.close()
            except Exception:
                pass
        tmp = getattr(self, "_epub_tmp", None)
        if tmp is not None:
            try:
                tmp.cleanup()
            except Exception:
                pass
            del self._epub_tmp
        super().close()

    # -- internal EPUB URLs ------------------------------------------- #

    def _epub_url(self, key: str, path: str, archive_url: str, kind: str = "chapter") -> str:
        origin = self.scraper.origin.rstrip("/")
        token = base64.urlsafe_b64encode(archive_url.encode("utf-8")).decode("ascii")
        token = token.rstrip("=")
        return f"{origin}/__epub__/{kind}/{quote(key, safe='')}/{quote(path, safe='/')}?src={token}"

    def _split_epub_url(self, url: str) -> Optional[Tuple[str, str, str]]:
        if not url:
            return None
        try:
            parsed = urlparse(url)
        except ValueError:
            return None
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 4 or parts[0] != "__epub__":
            return None
        key = unquote(parts[2])
        path = unquote("/".join(parts[3:]))
        token = (parse_qs(parsed.query).get("src") or [""])[0]
        archive_url = ""
        if token:
            try:
                token += "=" * (-len(token) % 4)
                archive_url = base64.urlsafe_b64decode(token).decode("utf-8")
            except Exception:
                archive_url = ""
        if not key or not path:
            return None
        return key, path, archive_url

    def _chapter_source(self, chapter: Chapter) -> Optional[Tuple[str, str, str]]:
        extra = chapter.get("extra") if isinstance(chapter.get("extra"), dict) else {}
        key = str(chapter.get("book_key") or extra.get("book_key") or "")
        path = str(chapter.get("epub_path") or extra.get("epub_path") or "")
        archive_url = str(chapter.get("archive_url") or extra.get("archive_url") or "")
        parsed = self._split_epub_url(chapter.url)
        if not key and parsed:
            key = parsed[0]
        if not path and parsed:
            path = parsed[1]
        if not archive_url and parsed:
            archive_url = parsed[2]
        if not key or not path:
            return None
        return key, path, archive_url

    # -- fetching / loading ------------------------------------------- #

    def fetch_epub_bytes(self, key: str) -> bytes:
        """Fetch one volume's raw EPUB. Only called when the archive is needed."""
        url = self._volume_urls_by_key.get(key)
        if url:
            return cast(bytes, self.scraper.get(url).content)
        return self.open_epub()

    def _ensure_book(self, key: str, archive_url: str = "") -> Optional[_Epub]:
        if archive_url and key not in self._volume_urls_by_key:
            self._volume_urls_by_key[key] = archive_url
        book = self._books.get(key)
        if book is not None:
            return book
        with self._book_lock(key):
            book = self._books.get(key)
            if book is not None:
                return book
            try:
                return self.load_book(
                    self.fetch_epub_bytes(key),
                    key=key,
                    archive_url=self._volume_urls_by_key.get(key, archive_url),
                )
            except Exception as e:
                logger.debug(f"Cannot load EPUB {key}: {e}")
                return None

    def _book_lock(self, key: str) -> threading.Lock:
        with self._book_locks_guard:
            return self._book_locks.setdefault(key, threading.Lock())

    def open_epub(self) -> bytes:
        """Return the raw bytes of a single EPUB. Override for custom auth."""
        url = self.epub_url or self.novel_url
        return cast(bytes, self.scraper.get(url).content)

    # -- parsing helpers ---------------------------------------------- #

    def _doc_soup(self, data: bytes) -> PageSoup:
        for parser in (self.scraper.parser, "lxml", "html.parser"):
            try:
                return PageSoup.create(data, parser=parser)
            except Exception:
                continue
        return PageSoup.create(data, parser="html.parser")

    def _find_opf(self, book: _Epub) -> str:
        container = "META-INF/container.xml"
        if container in book.entries:
            try:
                root = _xml_root(_safe_read(book.zip, container))
            except Exception as e:
                logger.debug(f"Cannot read {container}: {e}")
                root = None
            for rf in _iter_local(root, "rootfile"):
                path = _normalize_zip_path("", rf.get("full-path") or "")
                found = book.find(path) if path else None
                if found:
                    return found
        for name in sorted(book.entries):
            if name.lower().endswith(".opf"):
                return name
        return ""

    def load_book(self, data: bytes, key: str, archive_url: str = "", label: str = "") -> _Epub:
        """Parse an EPUB archive and register it under ``key``."""
        self._init_state()
        fd, path = tempfile.mkstemp(suffix=".epub", dir=self._epub_tmp.name)
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
        del data
        try:
            zf = zipfile.ZipFile(path)
        except Exception as e:
            raise LNException(f"Not a valid EPUB archive: {e}")
        book = _Epub(key, path, zf, archive_url)
        try:
            book.label = label
            book.opf_path = self._find_opf(book)
            if not book.opf_path:
                raise LNException("No OPF package found in EPUB")
            book.opf_dir = posixpath.dirname(book.opf_path)
            self._parse_opf(book)
            self._parse_toc(book)
            book.cover_path = self._resolve_cover(book)
        except Exception:
            zf.close()
            raise
        self._books[key] = book
        return book

    def _parse_opf(self, book: _Epub) -> None:
        try:
            root = _xml_root(_safe_read(book.zip, book.opf_path))
        except Exception as e:
            raise LNException(f"Unable to read OPF package: {e}")
        if root is None:
            raise LNException("Unable to parse OPF package")

        metadata = _find_local(root, "metadata")
        if metadata is None:
            metadata = root
        titles = [t for t in (_text(e) for e in _iter_local(metadata, "title")) if t]
        creators = [t for t in (_text(e) for e in _iter_local(metadata, "creator")) if t]
        languages = [t for t in (_text(e) for e in _iter_local(metadata, "language")) if t]
        description = _text(_find_local(metadata, "description"))
        if description and "<" in description:
            description = re.sub(r"<[^>]+>", " ", description)
        description = re.sub(r"\s+", " ", description).strip()

        cover_id = ""
        for meta in _iter_local(metadata, "meta"):
            if (meta.get("name") or "").strip().lower() == "cover":
                cover_id = (meta.get("content") or "").strip()
                break

        book.metadata = {
            "title": titles[0] if titles else "",
            "creators": creators,
            "language": languages[0] if languages else "",
            "description": description,
        }
        book.cover_id = cover_id

        manifest = _find_local(root, "manifest")
        for item in _iter_local(manifest, "item"):
            item_id = (item.get("id") or "").strip()
            href = item.get("href")
            if not item_id or href is None:
                continue
            path = _normalize_zip_path(book.opf_dir, href)
            media = (item.get("media-type") or "").strip()
            book.manifest[item_id] = {
                "id": item_id,
                "href": href,
                "path": path,
                "media": media,
                "properties": (item.get("properties") or "").strip(),
            }
            if path:
                book.media_by_path[path] = media

        spine = _find_local(root, "spine")
        if spine is not None:
            book.cover_id = cover_id
            toc_id = (spine.get("toc") or "").strip()
            for itemref in _iter_local(spine, "itemref"):
                idref = (itemref.get("idref") or "").strip()
                if idref:
                    book.spine.append((idref, (itemref.get("linear") or "yes").lower()))
            if toc_id:
                book.metadata["toc_id"] = toc_id

    def _parse_toc(self, book: _Epub) -> None:
        nav = None
        for item in book.manifest.values():
            if "nav" in item["properties"].split():
                nav = item
                break
        nav_path = book.find(nav["path"]) if nav else None
        if nav and nav_path:
            try:
                self._titles_from_nav(book, nav_path)
            except Exception as e:
                logger.debug(f"nav parse failed for {book.key}: {e}")

        ncx_path = self._find_ncx(book)
        if ncx_path:
            try:
                self._titles_from_ncx(book, ncx_path)
            except Exception as e:
                logger.debug(f"ncx parse failed for {book.key}: {e}")

    def _find_ncx(self, book: _Epub) -> Optional[str]:
        toc_id = book.metadata.get("toc_id")
        if toc_id and toc_id in book.manifest:
            path = book.find(book.manifest[toc_id]["path"])
            if path:
                return path
        for item in book.manifest.values():
            if item["media"] == "application/x-dtbncx+xml":
                path = book.find(item["path"])
                if path:
                    return path
        for name in sorted(book.entries):
            if name.lower().endswith(".ncx"):
                return name
        return None

    def _titles_from_nav(self, book: _Epub, path: str) -> None:
        soup = self._doc_soup(_safe_read(book.zip, path))
        nav = PageSoup()
        for node in soup.find_all("nav"):
            kind = str(node.get("epub:type") or node.get("role") or "").lower()
            if "toc" in kind:
                nav = node
                break
        if not nav:
            navs = soup.find_all("nav")
            nav = navs[0] if navs else soup
        base = posixpath.dirname(path)
        for a in nav.select("a[href]"):
            href = a.get("href")
            if not href or href.startswith(("#", "data:", "http")):
                continue
            actual = book.find(_normalize_zip_path(base, href))
            title = a.text
            if actual and title:
                book.nav_titles.setdefault(actual, title)

    def _titles_from_ncx(self, book: _Epub, path: str) -> None:
        root = _xml_root(_safe_read(book.zip, path))
        if root is None:
            return
        base = posixpath.dirname(path)
        for nav_point in _iter_local(root, "navPoint"):
            content = _find_local(nav_point, "content")
            if content is None:
                continue
            actual = book.find(_normalize_zip_path(base, content.get("src") or ""))
            label = _find_local(nav_point, "navLabel")
            title = _text(_find_local(label, "text")) if label is not None else ""
            if actual and title:
                book.nav_titles.setdefault(actual, title)

    def _resolve_cover(self, book: _Epub) -> Optional[str]:
        candidates: List[str] = []
        if book.cover_id and book.cover_id in book.manifest:
            candidates.append(book.manifest[book.cover_id]["path"])
        for item in book.manifest.values():
            if "cover-image" in item["properties"].split():
                candidates.append(item["path"])
        for item in book.manifest.values():
            if item["media"].startswith("image/") and (
                "cover" in item["id"].lower() or "cover" in item["href"].lower()
            ):
                candidates.append(item["path"])
        for path in candidates:
            resolved = self._cover_candidate(book, path)
            if resolved:
                return resolved
        return None

    def _cover_candidate(self, book: _Epub, path: str) -> Optional[str]:
        actual = book.find(path or "")
        if not actual:
            return None
        media = book.media_by_path.get(actual, "")
        if media.startswith("image/"):
            return actual
        if actual.lower().endswith(_CONTENT_EXT) or "html" in media:
            try:
                soup = self._doc_soup(_safe_read(book.zip, actual))
                img = soup.find("img")
                if img:
                    src = img.get("src")
                    if src:
                        inner = book.find(_normalize_zip_path(posixpath.dirname(actual), src))
                        if inner:
                            return inner
            except Exception:
                pass
        return None

    # -- chapter building --------------------------------------------- #

    def _is_matter(self, path: str, title: str = "") -> bool:
        name = posixpath.basename(path).lower()
        if _MATTER_NAME_RE.search(name):
            return True
        stem = name.rsplit(".", 1)[0]
        if _MATTER_STEM_RE.fullmatch(stem):
            return True
        title = (title or "").strip().strip("\"'“”‘’").strip()
        return bool(title and _MATTER_TITLE_RE.match(title))

    def _is_content_doc(self, path: str, media: str) -> bool:
        if media:
            return media in _CONTENT_MEDIA or media.startswith("text/html")
        return path.lower().endswith(_CONTENT_EXT)

    def _doc_title(self, book: _Epub, path: str) -> str:
        try:
            soup = self._doc_soup(_safe_read(book.zip, path))
        except Exception:
            return ""
        for tag in ("h1", "h2", "h3", "h4"):
            el = soup.find(tag)
            if el:
                text = el.text
                if text:
                    return text
        el = soup.find("title")
        if el:
            return el.text
        return ""

    def _doc_has_text(self, book: _Epub, path: str) -> bool:
        """True when a document has visible body text (not just images)."""
        try:
            soup = self._doc_soup(_safe_read(book.zip, path))
        except Exception:
            return False
        body = soup.find("body")
        node = body if body else soup
        return bool(node.get_text(" ", strip=True))

    def build_book_chapters(
        self,
        book: _Epub,
        volume_id: int,
        start_id: int = 1,
        skip_matter: bool = True,
    ) -> Tuple[List[Chapter], int]:
        """Turn a parsed book's reading order into chapters."""
        items: List[Dict[str, str]] = []
        seen = set()
        for idref, _linear in book.spine:
            item = book.manifest.get(idref)
            if not item:
                continue
            path = book.find(item["path"])
            if not path or path in seen:
                continue
            if not self._is_content_doc(path, item["media"]):
                continue
            seen.add(path)
            items.append(item)
        if not items:
            for item in sorted(book.manifest.values(), key=lambda x: x["path"]):
                path = book.find(item["path"])
                if path and path not in seen and self._is_content_doc(path, item["media"]):
                    seen.add(path)
                    items.append(item)

        titled: List[Tuple[Dict[str, str], str]] = []
        for item in items:
            found_path = book.find(item["path"])
            title = ""
            if found_path:
                title = book.nav_titles.get(found_path, "") or self._doc_title(book, found_path)
            titled.append((item, title))

        selected = titled
        if skip_matter and len(titled) > 1:
            kept = [(it, t) for it, t in titled if not self._is_matter(it["path"], t)]
            if kept:
                selected = kept
            first_text = next(
                (
                    index
                    for index, (item, _title) in enumerate(selected)
                    if self._doc_has_text(book, book.find(item["path"]) or "")
                ),
                None,
            )
            if first_text:
                selected = selected[first_text:]

        chapters: List[Chapter] = []
        chapter_id = start_id
        for item, title in selected:
            path = book.find(item["path"]) or ""
            chapters.append(
                Chapter(
                    id=chapter_id,
                    title=(title or f"Chapter {chapter_id}").strip(),
                    url=self._epub_url(book.key, path, book.archive_url),
                    volume=volume_id,
                    book_key=book.key,
                    epub_path=path,
                    archive_url=book.archive_url,
                )
            )
            chapter_id += 1
        return chapters, chapter_id

    def apply_book_metadata(self, novel: Novel, book: _Epub) -> None:
        """Fill novel metadata from a book, never overwriting what is set."""
        meta = book.metadata
        if not novel.title:
            novel.title = meta.get("title", "")
        if not novel.author and meta.get("creators"):
            novel.author = ", ".join(meta["creators"])
        if not novel.synopsis:
            novel.synopsis = meta.get("description", "")
        if not novel.language and not self.language:
            novel.language = meta.get("language", "")
        if not novel.cover_url and book.cover_path:
            novel.cover_url = self.book_cover_url(book) or ""

    def book_cover_url(self, book: _Epub) -> Optional[str]:
        """URL of a book's cover image, usable as novel.cover_url or a volume cover."""
        if not book.cover_path:
            return None
        return self._epub_url(book.key, book.cover_path, book.archive_url, kind="image")

    # -- Crawler API --------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self._init_state()
        archive_url = self.epub_url or novel.url
        if not archive_url:
            raise LNException("No EPUB URL for this novel")
        key = "v1"
        self._volume_urls_by_key[key] = archive_url
        book = self._ensure_book(key, archive_url)
        if book is None:
            raise LNException("Unable to load EPUB")
        self.apply_book_metadata(novel, book)
        chapters, _ = self.build_book_chapters(book, volume_id=1, start_id=1)
        novel.chapters = chapters
        novel.volumes = [Volume(id=1, title="Volume 1")]

    def _resolve_resource(self, book: _Epub, base_dir: str, src: str) -> Optional[str]:
        src = (src or "").strip()
        if not src:
            return None
        low = src.lower()
        if low.startswith("data:"):
            return None
        if low.startswith("//"):
            scheme = urlparse(book.archive_url).scheme or "https"
            return f"{scheme}:{src}"
        if low.startswith(("http://", "https://")):
            return src
        actual = book.find(_normalize_zip_path(base_dir, src))
        if not actual:
            return None
        return self._epub_url(book.key, actual, book.archive_url, kind="image")

    def download_chapter(self, chapter: Chapter) -> None:
        source = self._chapter_source(chapter)
        if not source:
            chapter.body = ""
            return
        key, path, archive_url = source
        book = self._ensure_book(key, archive_url)
        if book is None:
            chapter.body = ""
            return
        actual = book.find(path)
        if not actual:
            chapter.body = ""
            return
        try:
            data = _safe_read(book.zip, actual)
        except Exception as e:
            logger.debug(f"Cannot read {actual} from {key}: {e}")
            chapter.body = ""
            return
        soup = self._doc_soup(data)
        body = soup.find("body")
        if not body:
            body = soup
        chapter.body = self.cleaner.extract_contents(body)
        self.extract_chapter_images(chapter)

    def extract_chapter_images(self, chapter: Chapter) -> None:
        if not chapter.body or "<img" not in chapter.body:
            return
        source = self._chapter_source(chapter)
        if not source:
            return
        key, path, archive_url = source
        book = self._ensure_book(key, archive_url)
        if book is None:
            return
        base_dir = posixpath.dirname(path)
        soup = self.scraper.make_soup(chapter.body)
        changed = False
        for img in soup.select("img[src]"):
            src = img.get("src")
            if not src:
                continue
            resolved = self._resolve_resource(book, base_dir, src)
            if not resolved:
                continue
            img.attrs = {
                "src": resolved,
                "alt": hashlib.md5(resolved.encode("utf-8")).hexdigest() + ".jpg",
            }
            changed = True
        if changed:
            body = soup.find("body")
            chapter.body = body.inner_html if body else str(soup)

    def download_image(self, url: str, output_file: Path) -> None:
        source = self._split_epub_url(url)
        if not source:
            super().download_image(url, output_file)
            return
        key, path, archive_url = source
        book = self._ensure_book(key, archive_url)
        if book is None:
            raise LNException(f"Unknown EPUB archive: {key}")
        img = Image.open(BytesIO(_safe_read(book.zip, path)))
        if img.mode not in ("L", "RGB", "YCbCr", "RGBX"):
            if img.mode == "RGBa":
                img = img.convert("RGBA").convert("RGB")
            else:
                img = img.convert("RGB")
        with atomic_write(output_file) as tmp:
            img.save(tmp, "JPEG", optimized=True)


__all__ = ["EpubCrawler"]
