"""Crawler core: base classes and shared models.

Submodules are imported lazily via ``__getattr__`` so that ``import
lncrawl.core`` only pays for what is actually used. The ``TYPE_CHECKING``
block keeps these names statically resolvable for pyright.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scraper import PageSoup, Scraper

    from .cleaner import TextCleaner
    from .crawler import Crawler
    from .models import Chapter, CombinedSearchResult, Novel, SearchResult, Volume
    from .taskman import TaskManager

__all__ = [
    "Crawler",
    "PageSoup",
    "Scraper",
    "TaskManager",
    "TextCleaner",
    "Novel",
    "Volume",
    "Chapter",
    "SearchResult",
    "CombinedSearchResult",
]

# name -> submodule (relative to this package, or "scraper" for the external one)
_LAZY: dict[str, str] = {
    "PageSoup": "scraper",
    "Scraper": "scraper",
    "TextCleaner": ".cleaner",
    "Crawler": ".crawler",
    "Chapter": ".models",
    "CombinedSearchResult": ".models",
    "Novel": ".models",
    "SearchResult": ".models",
    "Volume": ".models",
    "TaskManager": ".taskman",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    package = None if module == "scraper" else __name__
    return getattr(import_module(module, package), name)
