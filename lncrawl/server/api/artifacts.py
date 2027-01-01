from fastapi import APIRouter, Path, Query, Security

from ...context import ctx
from ...dao import Artifact, LanguageCode, OutputFormat, User
from ..models import FormatAccess, Paginated
from ..security import ensure_user

# The root router
router = APIRouter()


@router.get(
    "s",
    summary="Returns a list of artifacts",
    dependencies=[Security(ensure_user)],
)
def list_artifacts(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=0, le=100),
    job_id: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    novel_id: str | None = Query(default=None),
    format: OutputFormat | None = Query(default=None),
    language: LanguageCode | None = Query(default=None),
    volume: int | None = Query(default=None),
) -> Paginated[Artifact]:
    return ctx.artifacts.list(
        limit=limit,
        offset=offset,
        user_id=user_id,
        job_id=job_id,
        format=format,
        novel_id=novel_id,
        language=language,
        volume=volume,
    )


@router.get("/enabled-formats", summary="Returns a list of enabled formats for the current user")
def get_enabled_formats(
    user: User = Security(ensure_user),
) -> list[OutputFormat]:
    return sorted(ctx.tier.enabled_formats(user))


@router.get("/formats", summary="Returns all formats, and the tier to have for those not enabled")
def get_formats(
    user: User = Security(ensure_user),
) -> list[FormatAccess]:
    # A format that this server cannot make is not offered for a higher tier
    formats = ctx.tier.enabled_formats(user) | ctx.binder.available_formats
    return [
        FormatAccess(format=format, needs=ctx.tier.format_needs(user, format))
        for format in sorted(formats)
    ]


@router.get(
    "/{artifact_id}",
    summary="Returns a artifact",
    dependencies=[Security(ensure_user)],
)
def get_artifact(
    artifact_id: str = Path(),
) -> Artifact:
    return ctx.artifacts.get(artifact_id)
