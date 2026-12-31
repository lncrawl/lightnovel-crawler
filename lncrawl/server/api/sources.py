from typing import Any

from fastapi import APIRouter, Body, Path, Query, Security
from fastapi.responses import StreamingResponse
from scraper import validate_url

from ...context import ctx
from ...dao import ActivityType, User
from ...exceptions import ServerErrors
from ...services.sources.local import check_spec, draft_source, spec_schema
from ...services.sources.workbench import (
    describe_page,
    merged_text,
    select_on_page,
    try_search,
    try_source,
)
from ..models import (
    CrawlerTestRequest,
    PageDigest,
    PageMatches,
    PageRequest,
    PageSelectRequest,
    PRCreateRequest,
    PRResponse,
    SourceContent,
    SourceDiagnosis,
    SourceDisableRequest,
    SourceDraft,
    SourceDraftRequest,
    SourceHealthItem,
    SourceItem,
    SourceProblem,
    SourceRelease,
    SourceSearchRequest,
    SourceTrial,
    SourceTrialRequest,
)
from ..security import ensure_admin, ensure_user
from ..slow import slow_json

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

    return slow_json(draft_source, req.url, req.again)


@router.post(
    "s/page",
    summary="Describe the structure of a page, to write a definition for it (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=PageDigest,
)
async def describe_source_page(req: PageRequest = Body(...)) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url
    return slow_json(describe_page, req.url, req.render)


@router.post(
    "s/page/select",
    summary="Try a CSS selector on a page (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=PageMatches,
)
async def select_on_source_page(req: PageSelectRequest = Body(...)) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url
    return slow_json(select_on_page, req.url, req.selector, req.attr, req.render)


@router.get(
    "/{domain}",
    summary="Get source item",
)
def get_source(domain: str) -> SourceItem:
    source = ctx.sources.get_source(domain)
    if source is None:
        raise ServerErrors.no_crawler.with_extra(domain)
    return source


# The errors stay with the administrators: they can name what this server is set up with, and
# each comes with the request of a user.
@router.get(
    "/{domain}/health",
    summary="How the jobs of a source ended lately",
    response_model_exclude={"reasons"},
)
def get_source_health(
    domain: str = Path(),
    days: int = Query(default=7, ge=1, le=14, description="How far back a job counts"),
) -> SourceHealthItem:
    return ctx.jobs.source_health(days, domain)[0]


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


@router.post(
    "/{domain}/merged",
    summary="Get a definition with everything it takes from its bases",
)
def merge_source(
    domain: str = Path(),
    req: SourceContent = Body(...),
) -> SourceContent:
    return SourceContent(content=merged_text(req.content, domain=domain))


@router.post(
    "/{domain}/trial",
    summary="Read a novel with a definition, and report each field (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=SourceTrial,
)
async def try_source_definition(
    domain: str = Path(),
    req: SourceTrialRequest = Body(...),
) -> StreamingResponse:
    if not validate_url(req.url):
        raise ServerErrors.invalid_url
    return slow_json(
        try_source,
        req.content,
        req.url,
        domain=domain,
        sample=req.sample,
        toc_pages=req.toc_pages,
    )


@router.post(
    "/{domain}/search",
    summary="Search a site with a definition (Admin only)",
    dependencies=[Security(ensure_admin)],
    response_model=SourceTrial,
)
async def search_with_source(
    domain: str = Path(),
    req: SourceSearchRequest = Body(...),
) -> StreamingResponse:
    return slow_json(try_search, req.content, req.query, domain=domain)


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


@router.put(
    "/{domain}/disabled",
    summary="Turn a source off on this server (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def disable_source(
    domain: str = Path(),
    req: SourceDisableRequest = Body(...),
) -> SourceItem:
    return ctx.sources.disable(domain, req.reason)


@router.delete(
    "/{domain}/disabled",
    summary="Turn a source on again that was turned off on this server (Admin only)",
    dependencies=[Security(ensure_admin)],
)
def enable_source(domain: str = Path()) -> SourceItem:
    return ctx.sources.enable(domain)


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
    if not user.is_admin:
        ctx.sources.get_domain(f"https://{domain}/")  # refuses one that is turned off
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
