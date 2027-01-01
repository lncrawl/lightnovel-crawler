"""What reads a site and prepares what was read for this application.

How a site is read is the work of `sourcelib`, which knows nothing about this application. This
module is where the two meet: it runs a definition, words what went wrong for a reader, and cleans
and numbers what came of it. The models are those of `sourcelib`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import logging
import math
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from pydantic.networks import HttpUrl
from sourcelib.models import Chapter, Novel, SearchResult, Volume

from ...context import ctx
from ...exceptions import LNException, OutdatedChapter
from ...utils.file_tools import atomic_write
from ...utils.safe_html import safe_html
from ...utils.text_tools import format_title, normalize
from ..network.diagnosis import answer_behind, blocking_layer
from .login import BROWSER_LOGIN, CHECK_LOGIN, CREDENTIALS, LOGIN_FORM, BrowserLoginPage, LoginForm
from .tiers import LEGACY

if TYPE_CHECKING:
    from scraper import Scraper

logger = logging.getLogger(__name__)

__all__ = ["Crawler", "picture_id"]

#: How the interpreter words a `{chapter.<name>}` that the chapter it was given has no value for.
_MISSING_CHAPTER_VALUE = re.compile(r"\{chapter\.([\w.]+)\} has no value")

#: What it means for a reader that a definition found nothing for one of these fields.
_FOUND_NOTHING = {
    "novel.title": (
        "No novel was found at this address. It may be the address of another page, or the site has"
        " changed since this source was written."
    ),
    "toc.items": (
        "No chapters were found at this address. It may not be the page of a novel, or the site has"
        " changed since this source was written."
    ),
    "chapter.body": (
        "No text was found on the page of this chapter. The site may have locked it, or has changed"
        " since this source was written."
    ),
}

#: How the field of an error starts that is about the address of the novel, which a definition
#: reads such a value from.
_FROM_ADDRESS = "vars."


def picture_id(chapter_id: str, url: str) -> str:
    """The id of the picture at *url* in a chapter, which its file is named after.

    *chapter_id* is that of the chapter in the database. Two novels can have a chapter with one
    address, as the same novel does under `/x` and `/x/`, and an id belongs to a single chapter.
    """
    return hashlib.md5(str([chapter_id, url]).encode()).hexdigest()


class Crawler:
    """Reads one site: with its definition, or by the shape of its pages where it has none.

    Every definition gets a subclass, because the address, the version and what a source can do are
    read from the class before there is an instance. `build_crawler` in
    services/sources/spec_tier.py makes them. What is set here is for a site without one.
    """

    #: The definition, and the folder it is from, which holds the hooks that it names.
    spec: Any = None
    root: Path | None = None

    base_url: list[str] = []

    language = ""
    has_mtl = False
    has_manga = False

    can_login = False
    can_search = False

    # Requests in a second. A site that nothing is known about is asked slowly.
    request_rate_limit: float = 1.0

    chapters_per_volume = 100

    version = 0

    # Stamped on what this crawler stores, beside its version. See tiers.py.
    tier = LEGACY

    # The novel being crawled, set before any stage runs. `download_chapter` receives only a
    # chapter, and a definition can need the address of the novel for one.
    novel_url: str = ""

    @classmethod
    def max_jobs(cls) -> int:
        """Jobs allowed to run against this source at once.

        A fairness bound rather than a throughput one. Measured, throughput keeps
        rising as this grows — a job is far more than its requests, and only the HTTP
        is capped by the scraper's per-address gate, so parsing, cleaning and storing
        overlap freely. What the cap protects is every *other* domain, because one
        source is otherwise free to occupy the whole runner pool.
        """
        if not cls.request_rate_limit:
            return 1
        rate = math.ceil(cls.request_rate_limit)
        return max(1, min(rate, ctx.config.scheduler.runner_concurrency))

    @classmethod
    def max_workers(cls) -> int:
        """Threads this crawler's task manager runs.

        One more than the scraper's per-address gate admits, which is not arbitrary:
        measured against a live source, throughput rises to gate+1 and is flat above
        it. The extra thread parses and stores a finished chapter while the others
        hold the permits, so the gate stays fed instead of idling through every parse.

        Deliberately not derived from `request_rate_limit`, which is an interval and
        says nothing about how many threads can be busy at once. Reading it as both is
        what left ten sources single-threaded for declaring no rate limit.
        """
        return max(1, ctx.config.crawler.max_sessions_per_exit) + 1

    def __init__(self, scraper: Scraper) -> None:
        """*scraper* is the session to read with. Every session shares what is known of a site."""
        from ..system.taskman import TaskManager

        self.scraper = scraper
        self.taskman = TaskManager(workers=self.max_workers())
        self._reader: Any | None = None

    def close(self) -> None:
        self.scraper.close()
        self.taskman.close()

    @property
    def reader(self) -> Any:
        """What reads the site. One for every instance, because it holds the state of a crawl."""
        if self._reader is None:
            if self.spec is None:
                from sourcelib.engine.guess import Guesser
                from sourcelib.net.scraper import UndescribedFetcher

                self._reader = Guesser(UndescribedFetcher(self.scraper))
            else:
                from sourcelib.engine.interpreter import Interpreter
                from sourcelib.net.scraper import ScraperFetcher

                self._reader = Interpreter.load(
                    self.spec, ScraperFetcher(self.scraper), root=self.root
                )
        return self._reader

    # ------------------------------------------------------------------------- #
    # Signing in
    # ------------------------------------------------------------------------- #

    @classmethod
    def browser_login(cls) -> BrowserLoginPage | None:
        """How to sign in to this site with a browser, if its `login` hook says."""
        declared = getattr(cls._login_hook(), BROWSER_LOGIN, None)
        return BrowserLoginPage(**declared) if declared else None

    @classmethod
    def login_form(cls) -> LoginForm:
        return LoginForm(**(getattr(cls._login_hook(), LOGIN_FORM, None) or {}))

    @classmethod
    def can_check_login(cls) -> bool:
        return callable(getattr(cls._login_hook(), CHECK_LOGIN, None))

    @classmethod
    def _login_hook(cls) -> Any | None:
        if cls.spec is None or cls.root is None:
            return None

        from sourcelib.engine.hooks import HookRegistry

        hooks = cls.spec.hooks
        reference = hooks if isinstance(hooks, str) else (hooks or {}).get("login")
        return HookRegistry(cls.root).load(reference) if reference else None

    def login(self, username_or_email: str, password_or_token: str) -> None:
        """Leave the login where the `login` hook of the definition finds it.

        The interpreter runs that hook once, before the first request, and leaves it to the
        application how a login reaches it. Here it is `ctx.state[CREDENTIALS]`.
        """
        self.reader.crawl.ctx.state[CREDENTIALS] = {
            "username": username_or_email,
            "password": password_or_token,
        }

    def check_login(self) -> None:
        """Ask the site whether it takes the login that `login` was given.

        Raises a ValueError with the reason when it does not. The `login` hook alone cannot say,
        since it may do no more than look at the shape of a token.
        """
        getattr(self._login_hook(), CHECK_LOGIN)(self.reader.crawl.ctx)

    # ------------------------------------------------------------------------- #
    # Reading the site
    # ------------------------------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        with self._reasons("The search did not work"):
            return self.reader.search(query)

    def read_novel(self, url: str) -> Novel:
        """The novel at *url*, with its volumes and chapters."""
        with self._reasons(
            "This novel could not be read",
            "This does not look like the address of a novel. It may be the address of one of its"
            " chapters: open the page of the novel on the site, and use that address.",
        ):
            novel = self.reader.read_novel(url)
        if self.spec is None:
            from sourcelib.engine.guess import VERDICT

            logger.warning(f"No source for {url}, so this is a guess: {novel.extras[VERDICT]}")
        return novel

    def download_chapter(self, chapter: Chapter) -> None:
        """Set the body of *chapter*."""
        from sourcelib.core.template import TemplateError

        # The interpreter needs the novel only for its address, so a bare stand-in is
        # enough. Reading the novel again here would fetch its page once per chapter.
        try:
            with self._reasons(
                "This chapter could not be read",
                "This source cannot read the address that the novel was added with. Add the novel"
                " again, with the address that it has on the site now.",
            ):
                self.reader.download_chapter(Novel(url=self.novel_url), chapter)
        except TemplateError as e:
            # The definition asks for `{chapter.<name>}`, which its chapter list gives, and this
            # chapter came from another list. Whoever stored it can read the list again.
            missing = _MISSING_CHAPTER_VALUE.match(str(e))
            if not missing:
                raise
            raise OutdatedChapter(
                "This chapter could not be read: the site does not list it any more, "
                f"or lists it without its `{missing[1]}`"
            ) from e

    @contextmanager
    def _reasons(self, failed: str, wrong_address: str = "") -> Iterator[None]:
        """Pass on why something of the site could not be read, worded for a reader.

        A hook raises a ValueError with the reason, such as an account that has no chapters left
        for today. What the interpreter raises names a field of the definition. As any other error
        both would be reported as a fault in the app.
        """
        from sourcelib.engine.report import CrawlError
        from sourcelib.net.protocol import FetchError

        answer: Exception | None = None
        try:
            yield
        except ValueError as e:
            if not self._is_from_hook(e):
                raise
            raise LNException(f"{failed}: {e}") from e
        except FetchError as e:
            # Every address that the definition knows for the page failed.
            answer = answer_behind(e)
            if answer is None:
                raise
        except CrawlError as e:
            # One of them gave a page. Another that was refused is the reason all the same, and one
            # that is not there is not.
            answer = answer_behind(e)
            if answer is None or blocking_layer(answer) is None:
                if e.field.startswith(_FROM_ADDRESS) and wrong_address:
                    raise LNException(wrong_address) from e
                raise LNException(_FOUND_NOTHING.get(e.field) or f"{failed}: {e}") from e
        if answer is not None:
            # Out here, as the error it was found behind must not become its cause in turn.
            raise answer

    def _is_from_hook(self, error: ValueError) -> bool:
        # A subclass, such as a JSONDecodeError, is something that the hook did not expect.
        frame = error.__traceback__
        if self.root is None or type(error) is not ValueError or not str(error) or frame is None:
            return False
        while frame.tb_next:
            frame = frame.tb_next
        return Path(frame.tb_frame.f_code.co_filename).resolve().is_relative_to(self.root.resolve())

    # ------------------------------------------------------------------------- #
    # Pictures
    # ------------------------------------------------------------------------- #

    def download_image(self, url: str, output_file: Path) -> None:
        """Download an image from the source and save it to the target file."""
        if not url:
            raise LNException("URL is missing")

        if output_file.is_file():
            os.utime(output_file)
            return

        self._save_image(url, output_file)

    def _save_image(self, url: str, output_file: Path) -> None:
        """Fetch the image at *url* and write it as a JPEG, over whatever is there."""
        if url.startswith("http"):
            ctx.scraper.pace_images(url)
        img = self.scraper.get_image(url)
        if img.mode not in ("L", "RGB", "YCbCr", "RGBX"):
            if img.mode == "RGBa":
                img = img.convert("RGBA").convert("RGB")
            else:
                img = img.convert("RGB")

        with atomic_write(output_file) as tmp:
            img.save(tmp, "JPEG", optimize=True)

    def download_cover(self, cover_url: str, cover_file: Path) -> None:
        from .cover.imgen import GENERATED_COVER_MARK, is_generated_cover

        try:
            if cover_url and is_generated_cover(cover_file):
                # A stand-in from a run that could not get the cover. It must not count as
                # the cover, or the real one is never asked for again.
                self._save_image(cover_url, cover_file)
            else:
                self.download_image(cover_url, cover_file)
            ctx.logger.debug(f"Cover saved: {cover_url} -> {cover_file}")
            return
        except Exception:
            if cover_url:
                ctx.logger.warn(
                    f"Cover download failed: {cover_url} -> {cover_file}",
                    exc_info=ctx.logger.is_debug,
                )

        if cover_file.is_file():
            os.utime(cover_file)
            return

        from .cover.imgen import generate_cover_image

        img = generate_cover_image()
        with atomic_write(cover_file) as tmp:
            img.save(tmp, "JPEG", optimize=True, comment=GENERATED_COVER_MARK)
        ctx.logger.debug(f"Cover generated: {cover_file}")

    # ------------------------------------------------------------------------- #
    # Preparing it for this application
    # ------------------------------------------------------------------------- #

    def format_novel(self, novel: Novel) -> None:
        if not novel.title:
            raise LNException("Novel title is missing")

        novel.title = format_title(novel.title)
        # Some sites give several names in one text.
        novel.authors = list(filter(None, map(format_title, novel.author.split(","))))
        novel.tags = list(filter(None, map(normalize, set(novel.tags))))
        novel.synopsis = safe_html(novel.synopsis, images=False).strip()

        total_volumes = len(novel.volumes)
        total_chapters = len(novel.chapters)

        novel.volumes.sort(key=lambda x: x.id)
        novel.chapters.sort(key=lambda x: x.id)

        if total_volumes == 0 and total_chapters > 0:
            total_volumes = math.ceil(total_chapters / self.chapters_per_volume)
            novel.volumes = [Volume(id=i + 1) for i in range(total_volumes)]

        vol_id_map: dict[int | None, int] = {}
        for index, volume in enumerate(novel.volumes):
            vol_id_map[volume.id] = index
            volume.id = index + 1
            volume.title = format_title(volume.title) or f"Volume {volume.id}"

        unknown_volume = Volume(id=total_volumes + 1, title="Unknown")

        for index, chapter in enumerate(novel.chapters):
            chapter.id = index + 1
            chapter.url = HttpUrl(chapter.url).encoded_string()
            chapter.title = format_title(chapter.title) or f"Chapter {chapter.id}"

            if chapter.volume not in vol_id_map:
                chapter.volume = 1 + (index // self.chapters_per_volume)

            vol_index = vol_id_map.get(chapter.volume, -1)
            if vol_index == -1 and novel.volumes[-1] != unknown_volume:
                novel.volumes.append(unknown_volume)

            chapter.volume = novel.volumes[vol_index].id

    def format_chapter(self, chapter: Chapter, chapter_id: str = "") -> None:
        """Clean the text of *chapter* and name its pictures.

        *chapter_id* is that of the chapter in the database, and empty where it is not stored.
        """
        if not chapter.title:
            raise LNException("Chapter title is missing")

        chapter.title = format_title(chapter.title)
        # A site's markup is shown inside the app and its e-books, so only what
        # formats text is kept: no script, no event handler, no form.
        chapter.body = safe_html(chapter.body).strip()
        chapter.success = bool(chapter.body)
        self._extract_images(chapter, chapter_id)

    def _extract_images(self, chapter: Chapter, chapter_id: str) -> None:
        if ctx.config.crawler.ignore_images or not chapter.body:
            return

        soup = self.scraper.make_soup(chapter.body)
        for img in soup.select("img[src]"):
            try:
                full_url = urljoin(chapter.url, img.get_attr("src").strip())
            except ValueError:
                continue
            if not full_url.startswith("http"):
                continue

            image_id = picture_id(chapter_id, full_url)
            img.attrs = {"src": f"images/{image_id}.jpg", "alt": image_id}
            chapter.images[image_id] = full_url

        if chapter.images:
            chapter.body = soup.body.inner_html
        soup.decompose()
