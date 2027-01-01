from sqlalchemy import Table
from sqlmodel import SQLModel

from ..enums import *  # noqa: F401,F403
from .activity import UserActivity
from .announcement import Announcement
from .artifact import Artifact
from .chapter import Chapter
from .chapter_image import ChapterImage
from .job import Job
from .library import Library, LibraryFavorite, LibraryNovel
from .novel import Novel, NovelGlossary
from .read_progress import ReadProgress
from .secrets import Secret
from .tag import NovelTag, Tag
from .translation import ChapterTranslation, NovelTranslation, VolumeTranslation
from .user import User, UserToken
from .volume import Volume

models: list[type[SQLModel]] = [
    UserActivity,
    User,
    UserToken,
    Tag,
    NovelTag,
    Library,
    LibraryNovel,
    LibraryFavorite,
    Novel,
    NovelTranslation,
    NovelGlossary,
    Volume,
    VolumeTranslation,
    Chapter,
    ChapterTranslation,
    ChapterImage,
    ReadProgress,
    Artifact,
    Job,
    Secret,
    Announcement,
]

tables: list[Table] = [
    getattr(model, "__table__")  # instance
    for model in models
    if hasattr(model, "__table__")
]
