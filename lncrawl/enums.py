from enum import Enum, IntEnum


class UserRole(str, Enum):
    USER = "user"
    ADMIN = "admin"
    LOCAL = "local"


class UserTier(IntEnum):
    """What a user may do, from `READER`, which is free, up to `SAGE`.

    Listed in order, lowest first. The numbers are what the database holds and are not
    the order: there were three tiers once, numbered 0 to 2, and each kept its number
    when two more came in between. Renumbering would have changed what every stored
    user has, and an older app could not read its own administrator any more. So never
    compare two tiers, or take the larger, by number. Use `rank`.
    """

    READER = 0
    BOOKWORM = 1
    COLLECTOR = 3
    SCHOLAR = 4
    SAGE = 2

    @property
    def rank(self) -> int:
        """The place in the order, `0` for the lowest."""
        return _TIER_ORDER.index(self)

    @classmethod
    def higher(cls, first: "UserTier", second: "UserTier | None") -> "UserTier":
        """The higher of two tiers. Nothing for the second one leaves the first."""
        if second is None or first.rank >= second.rank:
            return first
        return second


_TIER_ORDER: list[UserTier] = list(UserTier)


class JobType(IntEnum):
    NOVEL = 0
    NOVEL_BATCH = 1
    NOVEL_TRANSLATION = 2
    NOVEL_TRANSLATION_BATCH = 3
    FULL_NOVEL = 5
    FULL_NOVEL_BATCH = 6
    FULL_NOVEL_TRANSLATION = 7
    FULL_NOVEL_TRANSLATION_BATCH = 8
    CHAPTER = 10
    CHAPTER_BATCH = 11
    CHAPTER_TRANSLATION = 12
    CHAPTER_TRANSLATION_BATCH = 13

    VOLUME = 20
    VOLUME_BATCH = 21
    VOLUME_TRANSLATION = 22
    VOLUME_TRANSLATION_BATCH = 23
    IMAGE = 30
    IMAGE_BATCH = 31
    ARTIFACT = 40
    ARTIFACT_BATCH = 41
    SEARCH_SOURCE = 50
    SEARCH_ALL_SOURCES = 51
    FETCH_MISSING = 60
    FETCH_LATEST = 61


class JobStatus(IntEnum):
    PENDING = 0
    RUNNING = 1
    SUCCESS = 2
    FAILED = 3
    CANCELED = 4
    PAUSED = 5


class JobPriority(IntEnum):
    """One for each `UserTier`. The queue sorts by the number, so a higher one goes first."""

    LOW = 0
    NORMAL = 1
    HIGH = 2
    VERY_HIGH = 3
    HIGHEST = 4


class OutputFormat(str, Enum):
    json = "json"
    epub = "epub"
    text = "txt"
    pdf = "pdf"
    mobi = "mobi"
    docx = "docx"
    rtf = "rtf"
    fb2 = "fb2"
    azw3 = "azw3"
    lit = "lit"
    lrf = "lrf"
    pdb = "pdb"
    rb = "rb"
    tcr = "tcr"
    htmlz = "htmlz"
    kepub = "kepub"
    pmlz = "pmlz"
    snb = "snb"

    def __str__(self) -> str:
        return self.value


class NotificationItem(IntEnum):
    JOB_RUNNING = 10
    JOB_SUCCESS = 20
    JOB_FAILURE = 30
    JOB_CANCELED = 40
    NOVEL_SUCCESS = 50
    ARTIFACT_SUCCESS = 60


class NovelSort(str, Enum):
    popular = "popular"
    updated = "updated"
    created = "created"
    chapters = "chapters"
    title_asc = "title_asc"
    title_desc = "title_desc"


class ActivityType(IntEnum):
    LIBRARY = 1
    NOVEL = 2
    NOVEL_TRANSLATION = 3
    VOLUME = 4
    VOLUME_TRANSLATION = 5
    CHAPTER = 6
    CHAPTER_TRANSLATION = 7
    ACCOUNT = 8
    SOURCES = 9
    REQUEST = 10
    DOWNLOAD = 11
    ARTIFACT = 12


class LanguageCode(str, Enum):
    arabic = "ar"
    bangla = "bn"
    chinese = "zh"
    chinese_simplified = "zh-cn"
    chinese_traditional = "zh-tw"
    english = "en"
    french = "fr"
    german = "de"
    hindi = "hi"
    indonesian = "id"
    japanese = "ja"
    korean = "ko"
    portuguese = "pt"
    russian = "ru"
    spanish = "es"
    thai = "th"
    turkish = "tr"
    ukrainian = "uk"
    urdu = "ur"
    vietnamese = "vi"
