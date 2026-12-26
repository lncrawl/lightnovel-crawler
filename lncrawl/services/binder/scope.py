"""What an artifact covers: the whole novel, or one volume as a book of its own."""

from ...context import ctx
from ...dao import Artifact, LanguageCode, Novel, Volume


def single_volume(artifact: Artifact, language: LanguageCode | None) -> Volume | None:
    """The volume the artifact is limited to, or None when it covers the whole novel."""
    if artifact.volume is None:
        return None
    return ctx.volumes.find_translated(artifact.novel_id, artifact.volume, language)


def book_title(novel: Novel, volume: Volume | None) -> str:
    return f"{novel.title} - {volume.title}" if volume else novel.title


def book_id(novel: Novel, volume: Volume | None) -> str:
    """Reading apps take two files with the same id for the same book, and keep only one."""
    return f"{novel.id}-volume-{volume.serial}" if volume else novel.id
