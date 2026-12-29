import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, Body, Path, Query, Security
from fastapi.responses import StreamingResponse
from scraper import validate_url

from ...context import ctx
from ...dao import ActivityType, User
from ...exceptions import ServerErrors
from ...services.sources.local import check_spec, draft_source, spec_schema
from ..models import (
    CrawlerTestRequest,
    PRCreateRequest,
    PRResponse,
    SourceContent,
    SourceDiagnosis,
    SourceDraft,
    SourceDraftRequest,
    SourceItem,
    SourceProblem,
    SourceRelease,
)
from ..security import ensure_admin, ensure_user

router = APIRouter()


@router.get(
    "s",
    summary="Returns a list of supported sources",
)
def list_sources(
    skip_rejected: bool = Query(default=False, description="Send true to skip rejected sources"),
    user: User = Security(ensure_user),
) -> list[SourceItem]:
    ctx.activity.record(user.id, ActivityType.SOURCES, "sources")
    count = ctx.novels.list_domains()
    result = ctx.sources.list(
        include_rejected=not skip_rejected,
    )
    for item in result:
        item.total_novels = count.get(item.domain, 0)
    return result


@router.get(
    "s/release",
    summary="Get the version of the sources in use, and when it was installed",
)
def get_source_release() -> SourceRelease:
    return ctx.sources.release


@router.get(
    "s/schema",
    summary="Get the JSON Schema of a source definition",
)
def get_spec_schema() -> dict[str, Any]:
    return spec_schema()


@router.post(
    "s/draft",
    summary="Write a source definition from a novel URL (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=SourceDraft,
)
async def create_source_draft(req: SourceDraftRequest = Body(...)) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url

    async def respond() -> AsyncGenerator[str, None]:
        # It can take longer than a proxy waits for a silent response, and JSON may start with
        # any amount of whitespace.
        task = asyncio.create_task(asyncio.to_thread(draft_source, req.url))
        while not (await asyncio.wait([task], timeout=10))[0]:
            yield " "
        yield task.result().model_dump_json()

    return StreamingResponse(respond(), media_type="application/json")


@router.get(
    "/{domain}",
    summary="Get source item",
)
def get_source(domain: str) -> SourceItem:
    source = ctx.sources.get_source(domain)
    if source is None:
        raise ServerErrors.no_crawler.with_extra(domain)
    return source


@router.get(
    "/{domain}/diagnosis",
    summary="Explain why a source is failing (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def get_source_diagnosis(domain: str = Path()) -> SourceDiagnosis:
    return ctx.sources.diagnose(domain)


@router.get(
    "/{domain}/code",
    summary="Get source crawler file content",
)
def get_source_code(domain: str) -> str:
    ctx.sources.try_update()
    return ctx.github.get_source_code(domain)


@router.post(
    "/{domain}/check",
    summary="List what is wrong with a source definition",
)
def check_source(
    domain: str = Path(),
    req: SourceContent = Body(...),
) -> list[SourceProblem]:
    return check_spec(domain, req.content)


@router.put(
    "/{domain}/local",
    summary="Use this source on this server from now on (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def save_local_source(
    domain: str = Path(),
    req: SourceContent = Body(...),
) -> SourceItem:
    return ctx.sources.save_local(domain, req.content)


@router.delete(
    "/{domain}/local",
    summary="Go back to the published source, if there is one (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def remove_local_source(domain: str = Path()) -> SourceItem | None:
    return ctx.sources.remove_local(domain)


@router.get(
    "/{domain}/pr",
    summary="Create a GitHub PR with an edited source crawler",
)
def get_source_pr(domain: str = Path()) -> PRResponse:
    return ctx.github.fetch_source_pr(domain)


@router.post(
    "/{domain}/pr",
    summary="Create a GitHub PR with an edited source crawler",
)
def create_source_pr(
    domain: str = Path(),
    req: PRCreateRequest = Body(...),
    user: User = Security(ensure_user),
) -> PRResponse:
    return ctx.github.create_source_pr(user, domain, req)


@router.post(
    "/{domain}/test",
    summary="Test crawler source code against a novel URL (Admin only)",
)
async def test_source(
    domain: str = Path(),
    req: CrawlerTestRequest = Body(...),
    user: User = Security(ensure_user),
) -> StreamingResponse:
    if not user.is_admin and ctx.github.get_source_code(domain) != req.content:
        return StreamingResponse(
            "<!> Modified source code can only be executed by administrators."
            " Revert your changes or contact an admin to proceed.",
            media_type="text/plain",
        )
    return StreamingResponse(
        ctx.sources.test_source(req.url, req.content),
        media_type="text/event-stream",
    )
