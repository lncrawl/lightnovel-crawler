from fastapi import APIRouter, Body, Security

from ...context import ctx
from ...dao import User
from ..models import GithubConnectRequest, GithubSignIn, SponsorInfo
from ..security import ensure_user

# The root router
router = APIRouter()


@router.get("", summary="What a sponsorship on GitHub gives on this server")
def sponsor_info() -> SponsorInfo:
    return ctx.sponsors.info()


@router.post("/github/sign-in", summary="Get the address to sign in to GitHub at")
def github_sign_in(
    user: User = Security(ensure_user),
) -> GithubSignIn:
    return GithubSignIn(url=ctx.sponsors.sign_in_address(user))


@router.put("/github", summary="Connect the GitHub account that has just signed in")
def connect_github(
    user: User = Security(ensure_user),
    body: GithubConnectRequest = Body(description="What GitHub came back with"),
) -> User:
    return ctx.sponsors.connect(user, body.code, body.state)


@router.delete("/github", summary="Disconnect the GitHub account")
def disconnect_github(
    user: User = Security(ensure_user),
) -> User:
    return ctx.sponsors.disconnect(user)


@router.post("/check", summary="Look for the sponsorship of the current user now")
def check_sponsorship(
    user: User = Security(ensure_user),
) -> User:
    return ctx.sponsors.check(user)
