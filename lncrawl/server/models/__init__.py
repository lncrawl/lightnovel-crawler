"""Server request/response DTOs.

Re-exported lazily via ``__getattr__`` so that importing this package only
constructs the pydantic models a given caller actually touches. The
``TYPE_CHECKING`` block keeps every name statically resolvable for pyright.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .activity import UserActivityStats
    from .announcement import AnnouncementCreateRequest, AnnouncementUpdateRequest
    from .artifact import FormatAccess
    from .config import ConfigProperty, ConfigSection, ConfigUpdateRequest
    from .crawler import (
        BrowserLogin,
        LoginChoice,
        LoginData,
        LoginSite,
        LoginTest,
        ProxyItem,
        SignInPage,
        SiteLogin,
    )
    from .history import ContinueReadingResponse, ReadHistoryNovel
    from .job import (
        FetchChaptersRequest,
        FetchImagesRequest,
        FetchLatestRequest,
        FetchLibraryRequest,
        FetchMissingChaptersRequest,
        FetchNovelsRequest,
        FetchVolumesRequest,
        JobBulkRequest,
        JobPriorityRequest,
        MakeArtifactsRequest,
        QueueGroup,
        QueueStatus,
        SearchSourceRequest,
        TranslateChaptersRequest,
        TranslateNovelsRequest,
        TranslateVolumesRequest,
    )
    from .library import LibraryCreateRequest, LibraryItem, LibraryUpdateRequest
    from .link import OpenLinkRequest
    from .novel import ReadChapterResponse
    from .pagination import Paginated
    from .sources import (
        CrawlerInfo,
        CrawlerTestRequest,
        PageDigest,
        PageMatch,
        PageMatches,
        PageRequest,
        PageSelectRequest,
        PRCreateRequest,
        PRResponse,
        SourceBase,
        SourceContent,
        SourceDiagnosis,
        SourceDisableRequest,
        SourceDraft,
        SourceDraftRequest,
        SourceFailure,
        SourceHealthItem,
        SourceItem,
        SourceProblem,
        SourceRelease,
        SourceSearchRequest,
        SourceTrial,
        SourceTrialRequest,
        TrialFinding,
    )
    from .sponsor import (
        GithubConnectRequest,
        GithubLoginInfo,
        GithubSignIn,
        SponsorInfo,
        SponsorStep,
    )
    from .storage import (
        CleanupKey,
        StorageCleanup,
        StorageCleanupRun,
        StorageMeasure,
        StorageNovel,
        StorageOverview,
        StorageProgress,
        StorageUser,
    )
    from .update import AppUpdate
    from .user import (
        CreateRequest,
        ForgotPasswordRequest,
        LoginRequest,
        LoginResponse,
        NameUpdateRequest,
        PasswordUpdateRequest,
        PutNotificationRequest,
        ResetPasswordRequest,
        SendInviteRequest,
        SignupRequest,
        TokenResponse,
        UpdateRequest,
    )

__all__ = [
    # activity
    "UserActivityStats",
    # announcement
    "AnnouncementCreateRequest",
    "AnnouncementUpdateRequest",
    # artifact
    "FormatAccess",
    # app config
    "ConfigProperty",
    "ConfigSection",
    "ConfigUpdateRequest",
    # sources
    "PageDigest",
    "PageMatch",
    "PageMatches",
    "PageRequest",
    "PageSelectRequest",
    "SourceSearchRequest",
    "SourceTrial",
    "SourceTrialRequest",
    "TrialFinding",
    "CrawlerInfo",
    "CrawlerTestRequest",
    "SourceBase",
    "SourceContent",
    "SourceDiagnosis",
    "SourceDisableRequest",
    "SourceDraft",
    "SourceDraftRequest",
    "SourceFailure",
    "SourceHealthItem",
    "SourceItem",
    "SourceProblem",
    "SourceRelease",
    "PRCreateRequest",
    "PRResponse",
    # crawler
    "BrowserLogin",
    "LoginChoice",
    "LoginData",
    "LoginSite",
    "LoginTest",
    "SignInPage",
    "ProxyItem",
    "SiteLogin",
    # job
    "FetchNovelsRequest",
    "FetchLibraryRequest",
    "FetchVolumesRequest",
    "FetchChaptersRequest",
    "FetchImagesRequest",
    "FetchMissingChaptersRequest",
    "FetchLatestRequest",
    "JobBulkRequest",
    "JobPriorityRequest",
    "QueueGroup",
    "QueueStatus",
    "MakeArtifactsRequest",
    "TranslateNovelsRequest",
    "TranslateVolumesRequest",
    "TranslateChaptersRequest",
    "SearchSourceRequest",
    # library
    "LibraryCreateRequest",
    "LibraryUpdateRequest",
    "LibraryItem",
    # link
    "OpenLinkRequest",
    # novel
    "ReadChapterResponse",
    # pagination
    "Paginated",
    # user
    "LoginRequest",
    "TokenResponse",
    "LoginResponse",
    "SignupRequest",
    "CreateRequest",
    "UpdateRequest",
    "PasswordUpdateRequest",
    "NameUpdateRequest",
    "ForgotPasswordRequest",
    "ResetPasswordRequest",
    "PutNotificationRequest",
    "SendInviteRequest",
    # sponsor
    "GithubConnectRequest",
    "GithubLoginInfo",
    "GithubSignIn",
    "SponsorInfo",
    "SponsorStep",
    # history
    "ContinueReadingResponse",
    "ReadHistoryNovel",
    # storage
    "CleanupKey",
    "StorageCleanup",
    "StorageCleanupRun",
    "StorageMeasure",
    "StorageNovel",
    "StorageOverview",
    "StorageProgress",
    "StorageUser",
    # update
    "AppUpdate",
]

# name -> submodule holding it (relative to this package)
_LAZY: dict[str, str] = {
    "UserActivityStats": ".activity",
    "AnnouncementCreateRequest": ".announcement",
    "AnnouncementUpdateRequest": ".announcement",
    "FormatAccess": ".artifact",
    "ConfigProperty": ".config",
    "ConfigSection": ".config",
    "ConfigUpdateRequest": ".config",
    "BrowserLogin": ".crawler",
    "LoginChoice": ".crawler",
    "LoginData": ".crawler",
    "LoginSite": ".crawler",
    "LoginTest": ".crawler",
    "SignInPage": ".crawler",
    "ProxyItem": ".crawler",
    "SiteLogin": ".crawler",
    "ContinueReadingResponse": ".history",
    "ReadHistoryNovel": ".history",
    "FetchChaptersRequest": ".job",
    "FetchImagesRequest": ".job",
    "FetchLatestRequest": ".job",
    "FetchLibraryRequest": ".job",
    "FetchMissingChaptersRequest": ".job",
    "FetchNovelsRequest": ".job",
    "FetchVolumesRequest": ".job",
    "JobBulkRequest": ".job",
    "JobPriorityRequest": ".job",
    "MakeArtifactsRequest": ".job",
    "QueueGroup": ".job",
    "QueueStatus": ".job",
    "SearchSourceRequest": ".job",
    "TranslateChaptersRequest": ".job",
    "TranslateNovelsRequest": ".job",
    "TranslateVolumesRequest": ".job",
    "LibraryCreateRequest": ".library",
    "LibraryItem": ".library",
    "LibraryUpdateRequest": ".library",
    "OpenLinkRequest": ".link",
    "ReadChapterResponse": ".novel",
    "Paginated": ".pagination",
    "CrawlerInfo": ".sources",
    "CrawlerTestRequest": ".sources",
    "PRCreateRequest": ".sources",
    "PRResponse": ".sources",
    "PageDigest": ".sources",
    "PageMatch": ".sources",
    "PageMatches": ".sources",
    "PageRequest": ".sources",
    "PageSelectRequest": ".sources",
    "SourceSearchRequest": ".sources",
    "SourceTrial": ".sources",
    "SourceTrialRequest": ".sources",
    "TrialFinding": ".sources",
    "SourceBase": ".sources",
    "SourceContent": ".sources",
    "SourceDiagnosis": ".sources",
    "SourceDisableRequest": ".sources",
    "SourceDraft": ".sources",
    "SourceDraftRequest": ".sources",
    "SourceFailure": ".sources",
    "SourceHealthItem": ".sources",
    "SourceItem": ".sources",
    "SourceProblem": ".sources",
    "SourceRelease": ".sources",
    "GithubConnectRequest": ".sponsor",
    "GithubLoginInfo": ".sponsor",
    "GithubSignIn": ".sponsor",
    "SponsorInfo": ".sponsor",
    "SponsorStep": ".sponsor",
    "CleanupKey": ".storage",
    "StorageCleanup": ".storage",
    "StorageCleanupRun": ".storage",
    "StorageMeasure": ".storage",
    "StorageNovel": ".storage",
    "StorageOverview": ".storage",
    "StorageProgress": ".storage",
    "StorageUser": ".storage",
    "AppUpdate": ".update",
    "CreateRequest": ".user",
    "ForgotPasswordRequest": ".user",
    "LoginRequest": ".user",
    "LoginResponse": ".user",
    "NameUpdateRequest": ".user",
    "PasswordUpdateRequest": ".user",
    "PutNotificationRequest": ".user",
    "ResetPasswordRequest": ".user",
    "SendInviteRequest": ".user",
    "SignupRequest": ".user",
    "TokenResponse": ".user",
    "UpdateRequest": ".user",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    return getattr(import_module(module, __name__), name)
