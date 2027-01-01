"""What asks the embedded `lncrawl-translator` package, for any text.

Translation runs in-process: the package's `TranslatorService` (stateless,
multi-engine, glossary-aware) is owned lazily here, and its dashboard is mounted
into the server API.

The package refuses a request that is over one of its limits before it asks
any engine, so what is sent is cut to them here: see `_limit`.
"""

from collections.abc import Callable
from functools import cached_property
from threading import Event
from typing import TYPE_CHECKING, Any, TypeVar

from ...context import ctx
from ...enums import LanguageCode
from ...exceptions import AbortedException, ServerErrors

if TYPE_CHECKING:
    from translator import (
        TranslateHtmlResponse,
        TranslateTextResponse,
        TranslatorService,
    )

T = TypeVar("T")

# The package's request limits, for a version of it that does not name one: the glossary
# limit came with 0.4.0. A limit that is not there is not enforced either.
_MAX_CONTEXT_CHARS = 5_000
_MAX_GLOSSARY_TERMS = 50_000


def language_code(lang: Any) -> str:
    """The bare language code, e.g. 'en' (enum members stringify to their name otherwise)."""
    return lang.value if isinstance(lang, LanguageCode) else str(lang)


def _limit(name: str, default: int) -> int:
    """A request limit of the installed translator package, by its name in
    `translator.schemas`. A request over one fails as a whole, whatever the engine."""
    from translator import schemas

    value: Any = getattr(schemas, name, None)
    return value if isinstance(value, int) and value > 0 else default


def plain_text(html: str) -> str:
    """The text of `html`, read the way the package reads a chapter to look for
    glossary terms in it."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html, "html.parser").get_text(" ")


def _terms_in(glossary: dict[str, str] | None, text: str) -> dict[str, str]:
    """The terms of `glossary` that occur in `text`, and no more of them than one
    request may carry.

    The package makes the same search and hands an engine nothing else, so a term left
    out here would not have been used. Sending them all only got the request refused
    once a long novel had collected enough of them.
    """
    if not glossary:
        return {}
    found: dict[str, str] = {k: v for k, v in glossary.items() if k and k in text}
    limit = _limit("MAX_GLOSSARY_TERMS", _MAX_GLOSSARY_TERMS)
    if len(found) > limit:
        # The longer a term, the less likely it is in the text by accident.
        found = {k: found[k] for k in sorted(found, key=len, reverse=True)[:limit]}
    return found


class TranslationEngine:
    @cached_property
    def engine(self) -> "TranslatorService":
        """The embedded translator: engines, routing, and rate limits run
        in-process on the package's own event-loop thread. Its config file
        lives in the app data dir and is edited via the mounted dashboard."""
        from translator import TranslatorService

        return TranslatorService(config_path=ctx.config.translator.config_file)

    def close(self) -> None:
        engine = self.__dict__.pop("engine", None)
        if engine:
            engine.close()

    def detect_language(self, text: str) -> str | None:
        """Locally detected ISO 639-1 code for `text`, or None when unknown.
        No engine quota and no event loop involved."""
        from translator import detect_code

        return detect_code(text)

    def _invoke(self, call: Callable[[], T]) -> T:
        """Run an engine call, mapping the package's error taxonomy to ServerErrors."""
        from translator import AbortedError, ApiError, InvalidRequestError

        try:
            return call()
        except AbortedError as e:
            raise AbortedException(str(e)) from e
        except ApiError as e:
            if e.status_code == 503:
                retry = e.retry_after_seconds
                extra = f"retry after {retry}s" if retry else (e.message or "all engines busy")
                raise ServerErrors.translation_quota_exhausted.with_extra(extra) from e
            raise ServerErrors.translation_failure.with_extra(
                f"{e.status_code}: {e.message}".strip()
            ) from e
        except InvalidRequestError as e:
            raise ServerErrors.translation_failure.with_extra(e.message) from e

    def _translate_texts(
        self,
        texts: list[str],
        target: Any,
        *,
        source: str | None = None,
        glossary: dict[str, str] | None = None,
        context: str | None = None,
        signal: Event | None = None,
    ) -> "TranslateTextResponse":
        payload: dict[str, Any] = {
            "texts": texts,
            "target_lang": language_code(target),
            "glossary": _terms_in(glossary, "\n".join(texts)),
        }
        if source:
            payload["source_lang"] = source
        if context:
            payload["context"] = context[: _limit("MAX_CONTEXT_CHARS", _MAX_CONTEXT_CHARS)]
        return self._invoke(
            lambda: self.engine.translate_text(
                payload,
                signal=signal,
                timeout=ctx.config.translator.request_timeout,
            )
        )

    def _translate_html(
        self,
        html: str,
        target: Any,
        *,
        source: str | None = None,
        glossary: dict[str, str] | None = None,
        context: dict[str, str] | None = None,
        extract_terms: bool = True,
        signal: Event | None = None,
    ) -> "TranslateHtmlResponse":
        payload: dict[str, Any] = {
            "html": html,
            "target_lang": language_code(target),
            "glossary": _terms_in(glossary, plain_text(html)) if glossary else {},
            "extract_terms": extract_terms,
        }
        if source:
            payload["source_lang"] = source
        if context:
            # Every field is a hint to the engine, so the start of a long one will do.
            limit = _limit("MAX_CONTEXT_CHARS", _MAX_CONTEXT_CHARS)
            payload["context"] = {k: v[:limit] for k, v in context.items() if v}
        return self._invoke(
            lambda: self.engine.translate_html(
                payload,
                signal=signal,
                timeout=ctx.config.translator.request_timeout,
            )
        )
