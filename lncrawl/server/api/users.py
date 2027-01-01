from fastapi import APIRouter, Body, Path, Query, Response, Security
from fastapi.security import HTTPAuthorizationCredentials

from ...context import ctx
from ...dao import User, UserTier
from ...exceptions import ServerErrors
from ..models import CreateRequest, Paginated, UpdateRequest, UserActivityStats
from ..security import bearer_auth, ensure_user, keep_signed_in

# The root router
router = APIRouter()


@router.get("s", summary="Get list of users")
def list_users(
    search: str = Query(default=""),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=0, le=100),
    referrer: str | None = Query(None),
    is_verified: bool | None = Query(None),
    is_active: bool | None = Query(None),
    tier: UserTier | None = Query(
        None, description="The tier a user has, with what a sponsorship gives"
    ),
    is_sponsor: bool | None = Query(
        None, description="Whether a sponsorship gives the user a tier"
    ),
) -> Paginated[User]:
    return ctx.users.list(
        offset,
        limit,
        search=search,
        referrer=referrer,
        is_verified=is_verified,
        is_active=is_active,
        tier=tier,
        is_sponsor=is_sponsor,
    )


@router.post("", summary="Create an user")
def create_user(
    body: CreateRequest = Body(
        default=...,
        description="The signup request",
    ),
) -> User:
    return ctx.users.create(body)


@router.get("/{user_id}", summary="Get the user")
def get_user(
    user_id: str = Path(),
) -> User:
    return ctx.users.get(user_id)


@router.put("/{user_id}", summary="Update the user")
def update_user(
    response: Response,
    user: User = Security(ensure_user),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
    body: UpdateRequest = Body(
        default=...,
        description="The signup request",
    ),
    user_id: str = Path(),
) -> bool:
    if user_id == user.id:
        body.role = None
        body.is_active = None
    ctx.users.update(user_id, body)
    if user_id == user.id and body.password is not None:
        keep_signed_in(response, bearer)
    return True


@router.get("/{user_id}/activity-stats", summary="Get activity stats for a user")
def get_user_activity_stats(
    user_id: str = Path(),
) -> UserActivityStats:
    return ctx.activity.get_user_stats(user_id)


@router.delete("/{user_id}", summary="Delete the user")
def delete_user(
    user: User = Security(ensure_user),
    user_id: str = Path(),
) -> bool:
    if user.id == user_id:
        raise ServerErrors.can_not_delete_self
    ctx.users.remove(user_id)
    return True
