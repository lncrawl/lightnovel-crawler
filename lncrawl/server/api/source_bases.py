from fastapi import APIRouter, Body, Path, Security
from fastapi.responses import StreamingResponse
from scraper import validate_url

from ...context import ctx
from ...dao import User
from ...exceptions import ServerErrors
from ...services.sources.bases import base_code, check_base, get_base, list_bases
from ...services.sources.workbench import merged_text, try_search, try_source
from ..models import (
    CrawlerTestRequest,
    PRCreateRequest,
    PRResponse,
    SourceBase,
    SourceContent,
    SourceProblem,
    SourceSearchRequest,
    SourceTrial,
    SourceTrialRequest,
)
from ..security import ensure_admin, ensure_user
from ..slow import slow_json

router = APIRouter()


@router.get(
    "s",
    summary="Returns the definitions that sources extend",
)
def list_source_bases() -> list[SourceBase]:
    return list_bases()


@router.get(
    "/{name}",
    summary="Get a base",
)
def get_source_base(name: str = Path()) -> SourceBase:
    return get_base(name)


@router.get(
    "/{name}/code",
    summary="Get the content of a base",
)
def get_source_base_code(name: str = Path()) -> str:
    return base_code(name)


@router.post(
    "/{name}/check",
    summary="List what is wrong with a base, and which sites it would break",
)
def check_source_base(
    name: str = Path(),
    req: SourceContent = Body(...),
) -> list[SourceProblem]:
    return check_base(name, req.content)


@router.post(
    "/{name}/merged",
    summary="Get a base with everything it takes from the ones it extends",
)
def merge_source_base(
    name: str = Path(),
    req: SourceContent = Body(...),
) -> SourceContent:
    return SourceContent(content=merged_text(req.content, base=name))


@router.post(
    "/{name}/trial",
    summary="Read a novel of a site that extends this base, and report each field (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=SourceTrial,
)
async def try_source_base(
    name: str = Path(),
    req: SourceTrialRequest = Body(...),
) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url
    return slow_json(
        try_source, req.content, req.url, base=name, sample=req.sample, toc_pages=req.toc_pages
    )


@router.post(
    "/{name}/search",
    summary="Search a site that extends this base (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=SourceTrial,
)
async def search_with_source_base(
    name: str = Path(),
    req: SourceSearchRequest = Body(...),
) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url
    return slow_json(try_search, req.content, req.query, base=name, url=req.url)


@router.put(
    "/{name}/local",
    summary="Use this base on this server from now on (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def save_local_source_base(
    name: str = Path(),
    req: SourceContent = Body(...),
) -> SourceBase:
    return ctx.sources.save_base(name, req.content)


@router.delete(
    "/{name}/local",
    summary="Go back to the published base, if there is one (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def remove_local_source_base(name: str = Path()) -> SourceBase | None:
    return ctx.sources.remove_base(name)


@router.get(
    "/{name}/pr",
    summary="Get the open GitHub PR for a base",
)
def get_source_base_pr(name: str = Path()) -> PRResponse:
    return ctx.github.fetch_base_pr(name)


@router.post(
    "/{name}/pr",
    summary="Create a GitHub PR with an edited base",
)
def create_source_base_pr(
    name: str = Path(),
    req: PRCreateRequest = Body(...),
    user: User = Security(ensure_user),
) -> PRResponse:
    return ctx.github.create_base_pr(user, name, req)


@router.post(
    "/{name}/test",
    summary="Read a novel from a site that extends this base, with the given content",
)
async def test_source_base(
    name: str = Path(),
    req: CrawlerTestRequest = Body(...),
    user: User = Security(ensure_user),
) -> StreamingResponse:
    if not user.is_admin and base_code(name) != req.content:
        return StreamingResponse(
            "<!> A modified base can only be run by administrators."
            " Revert your changes or contact an admin to proceed.",
            media_type="text/plain",
        )
    return StreamingResponse(
        ctx.sources.test_source(req.url, req.content, name),
        media_type="text/event-stream",
    )
