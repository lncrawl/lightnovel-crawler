from fastapi import APIRouter, Security

from ...enums import UserRole
from ..security import ensure_admin, ensure_admin_here, ensure_user
from .admin import router as admin
from .announcements import router as announcement
from .app_links import router as app_link
from .artifacts import router as artifact
from .auth import router as auth
from .browser_logins import router as browser_logins
from .chapters import router as chapter
from .history import router as history
from .jobs import router as job
from .libraries import router as library
from .meta import router as metadata
from .novels import router as novel
from .settings import router as settings
from .site_logins import router as site_logins
from .source_bases import router as source_bases
from .sources import router as sources
from .sponsor import router as sponsor
from .updates import router as updates
from .user_browsers import router as user_browsers
from .users import router as user
from .volumes import router as volume

router = APIRouter()

router.include_router(
    auth,
    prefix="/auth",
    tags=["Auth"],
)

router.include_router(
    user,
    prefix="/user",
    tags=["Users"],
    dependencies=[Security(ensure_admin)],
)

router.include_router(
    settings,
    prefix="/settings",
    tags=["Settings"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    sponsor,
    prefix="/sponsor",
    tags=["Sponsorship"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    site_logins,
    prefix="/site-login",
    tags=["Site Logins"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    browser_logins,
    prefix="/browser-login",
    tags=["Site Logins"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    user_browsers,
    prefix="/user-browser",
    tags=["User Browsers"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    job,
    prefix="/job",
    tags=["Jobs"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    novel,
    prefix="/novel",
    tags=["Novels"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    library,
    prefix="/library",
    tags=["Libraries"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    volume,
    prefix="/volume",
    tags=["Volumes"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    chapter,
    prefix="/chapter",
    tags=["Chapters"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    artifact,
    prefix="/artifact",
    tags=["Artifacts"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    history,
    prefix="/read-history",
    tags=["Read History"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    metadata,
    prefix="/meta",
    tags=["Metadata"],
)

router.include_router(
    announcement,
    prefix="/announcement",
    tags=["Announcements"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    source_bases,
    prefix="/source-base",
    tags=["Sources"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    sources,
    prefix="/source",
    tags=["Sources"],
    dependencies=[Security(ensure_user)],
)

router.include_router(
    admin,
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Security(ensure_admin)],
)


router.include_router(
    updates,
    prefix="/app-update",
    tags=["Desktop App"],
    dependencies=[Security(ensure_admin_here, scopes=[UserRole.LOCAL])],
)

router.include_router(
    app_link,
    prefix="/app-link",
    tags=["Desktop App"],
    dependencies=[Security(ensure_admin_here, scopes=[UserRole.LOCAL])],
)


@router.api_route("/ping", methods=["GET", "HEAD", "OPTIONS"], include_in_schema=False)
def ping() -> str:
    return "pong"
