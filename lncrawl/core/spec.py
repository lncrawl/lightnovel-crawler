"""A crawler that reads its site from a declarative spec.

The interpreter lives in its own package and knows nothing about this application, so this
module is where the two meet: it runs a spec behind the `Crawler` interface, and it maps the
interpreter's models onto this application's.

`sourcelib` is imported where it is used, because a missing interpreter means no spec tier, not a
broken application.

The mapping below should stay a copy rather than a translation. If it starts *fixing up* values
instead of moving them, the two sets of models have diverged and replacing this application's
core stops being a deletion.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any, NamedTuple

from ..exceptions import LNException, OutdatedChapter
from .crawler import Crawler
from .diagnosis import answer_behind, blocking_layer
from .models import Chapter, Novel, SearchResult, Volume
from .tiers import SPEC

__all__ = ["CREDENTIALS", "BrowserLoginPage", "LoginForm", "SpecCrawler", "to_novel"]

#: The key in a hook's `ctx.state` under which a login is given: `username` and `password`.
CREDENTIALS = "credentials"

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

# What the file of a `login` hook may have beside the hook, for this application. The hook alone
# knows what it takes for a login. None of it is part of the format, which leaves how a login
# reaches a hook to the application.
_BROWSER_LOGIN = "BROWSER_LOGIN"
_LOGIN_FORM = "LOGIN_FORM"
_CHECK_LOGIN = "check_login"


class BrowserLoginPage(NamedTuple):
    """Where a person signs in to a site, and what of it is the login."""

    url: str
    #: The username that the hook expects with it.
    username: str
    #: The cookie whose value is the password of the login.
    cookie: str = ""
    #: For a site that keeps its login in local storage: how the key starts, and the name of the
    #: password in the JSON that is kept under it.
    storage: str = ""
    field: str = ""

    def password(self, cookies: Mapping[str, str], local_storage: Mapping[str, str]) -> str:
        """The login in what a browser window left, or nothing when nobody signed in."""
        if not self.storage:
            return cookies.get(self.cookie, "")
        for key, value in local_storage.items():
            if key.startswith(self.storage):
                try:
                    return str(json.loads(value)[self.field] or "")
                except (ValueError, KeyError, TypeError):
                    continue
        return ""


@dataclass(frozen=True)
class LoginForm:
    """What to ask for, where the site has another meaning for a username and a password."""

    #: What the password is, such as an access token.
    password: str = ""
    #: Where to find it.
    help: str = ""
    #: What to know before using the login, such as what it spends.
    note: str = ""
    #: The only usernames that the hook takes, each with what it does.
    usernames: Mapping[str, str] = field(default_factory=dict)


class SpecCrawler(Crawler):
    """Crawls a host by interpreting its spec.

    Every host gets a subclass of its own, because the address, the version and what a source can
    do are read from the class before there is an instance. `build_crawler` in
    services/sources/spec_tier.py makes them.
    """

    tier = SPEC

    spec: Any

    #: The definitions repository, which holds the base and the hooks that the spec names.
    root: Path

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._interpreter: Any | None = None

    @property
    def interpreter(self) -> Any:
        """One for every instance, because it holds the state of a crawl."""
        if self._interpreter is None:
            from sourcelib.engine.interpreter import Interpreter  # type: ignore
            from sourcelib.net.scraper import ScraperFetcher  # type: ignore

            self._interpreter = Interpreter.load(
                self.spec, ScraperFetcher(session=self.scraper), root=self.root
            )
        return self._interpreter

    @classmethod
    def browser_login(cls) -> BrowserLoginPage | None:
        """How to sign in to this site with a browser, if its `login` hook says."""
        declared = getattr(cls._login_hook(), _BROWSER_LOGIN, None)
        return BrowserLoginPage(**declared) if declared else None

    @classmethod
    def login_form(cls) -> LoginForm:
        return LoginForm(**(getattr(cls._login_hook(), _LOGIN_FORM, None) or {}))

    @classmethod
    def can_check_login(cls) -> bool:
        return callable(getattr(cls._login_hook(), _CHECK_LOGIN, None))

    @classmethod
    def _login_hook(cls) -> Any | None:
        from sourcelib.engine.hooks import HookRegistry  # type: ignore

        hooks = cls.spec.hooks
        reference = hooks if isinstance(hooks, str) else (hooks or {}).get("login")
        return HookRegistry(cls.root).load(reference) if reference else None

    def login(self, username_or_email: str, password_or_token: str) -> None:
        """Leave the login where the `login` hook of the definition finds it.

        The interpreter runs that hook once, before the first request, and leaves it to the
        application how a login reaches it. Here it is `ctx.state[CREDENTIALS]`.
        """
        self.interpreter.crawl.ctx.state[CREDENTIALS] = {
            "username": username_or_email,
            "password": password_or_token,
        }

    def check_login(self) -> None:
        """Ask the site whether it takes the login that `login` was given.

        Raises a ValueError with the reason when it does not. The `login` hook alone cannot say,
        since it may do no more than look at the shape of a token.
        """
        getattr(self._login_hook(), _CHECK_LOGIN)(self.interpreter.crawl.ctx)

    def search(self, query: str) -> Iterable[SearchResult]:
        with self._reasons("The search did not work"):
            return _search_results(self.interpreter.search(query))

    def read_novel(self, novel: Novel) -> None:
        with self._reasons(
            "This novel could not be read",
            "This does not look like the address of a novel. It may be the address of one of its"
            " chapters: open the page of the novel on the site, and use that address.",
        ):
            source = self.interpreter.read_novel(str(novel.url))
        to_novel(source, novel)

    def download_chapter(self, chapter: Chapter) -> None:
        from sourcelib.core.template import TemplateError  # type: ignore

        # The interpreter needs the novel only for its address, so a bare stand-in is
        # enough. Reading the novel again here would fetch its page once per chapter.
        try:
            with self._reasons(
                "This chapter could not be read",
                "This source cannot read the address that the novel was added with. Add the novel"
                " again, with the address that it has on the site now.",
            ):
                source = self.interpreter.download_chapter(
                    _as_source_novel(self.novel_url or self.base_url[0]),
                    _as_source_chapter(chapter),
                )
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
        chapter.body = source.body
        chapter.images = dict(source.images or {})

    @contextmanager
    def _reasons(self, failed: str, wrong_address: str = "") -> Iterator[None]:
        """Pass on why something of the site could not be read, worded for a reader.

        A hook raises a ValueError with the reason, such as an account that has no chapters left
        for today. What the interpreter raises names a field of the definition. As any other error
        both would be reported as a fault in the app.
        """
        from sourcelib.engine.report import CrawlError  # type: ignore
        from sourcelib.net.protocol import FetchError  # type: ignore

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
        if type(error) is not ValueError or not str(error) or frame is None:
            return False
        while frame.tb_next:
            frame = frame.tb_next
        return Path(frame.tb_frame.f_code.co_filename).resolve().is_relative_to(self.root.resolve())


def to_novel(source: Any, novel: Novel) -> None:
    """Copy an interpreter Novel onto this application's, in place.

    One field genuinely differs: the interpreter carries `authors` as a list, because that is
    what a two-author site has and what `all: true` yields. This application stores one
    comma-joined string, so the join happens here and nowhere else. When the application takes
    the list, this line goes and the adapter is a pure copy.
    """
    novel.title = source.title or novel.title
    novel.cover_url = source.cover_url or ""
    novel.author = ", ".join(a for a in source.authors if a)
    novel.synopsis = source.synopsis or ""
    novel.tags = list(source.tags or [])
    if source.language:
        novel.language = source.language
    # Kept with the novel's extras. Set even when empty, so a refresh clears what is gone.
    novel.status = source.status
    novel.alt_titles = list(source.alt_titles)
    novel.translators = list(source.translators)
    novel.is_manga = source.is_manga
    novel.is_mtl = source.is_mtl

    novel.volumes = [Volume(id=v.id, title=v.title) for v in source.volumes]
    novel.chapters = [
        Chapter(
            id=c.id,
            url=c.url,
            title=c.title,
            volume=c.volume,
            **_other_fields(c.extras),
        )
        for c in source.chapters
    ]


def _other_fields(extras: Mapping[str, Any] | None) -> dict[str, Any]:
    """*extras* without the names passed beside them, which a definition is free to use too."""
    taken = ("id", "url", "title", "volume", "info")
    return {k: v for k, v in (extras or {}).items() if k not in taken}


def _search_results(rows: Iterable[Any]) -> list[SearchResult]:
    return [
        SearchResult(title=r.title, url=r.url, info=r.info, **_other_fields(r.extras)) for r in rows
    ]


def _as_source_novel(url: str) -> Any:
    from sourcelib.models import Novel as SourceNovel  # type: ignore[import-not-found]

    return SourceNovel(url=str(url))


def _as_source_chapter(chapter: Chapter) -> Any:
    from sourcelib.models import Chapter as SourceChapter  # type: ignore[import-not-found]

    known = ("id", "url", "title", "volume", "body", "images", "success")
    return SourceChapter(
        id=int(chapter.id),
        url=str(chapter.url or ""),
        title=str(chapter.title or ""),
        volume=chapter.volume,
        extras={k: v for k, v in chapter.items() if k not in known and not k.startswith("__")},
    )
