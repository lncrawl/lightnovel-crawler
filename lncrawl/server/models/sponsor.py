from pydantic import BaseModel, Field

from ...dao import UserTier


class SponsorStep(BaseModel):
    tier: UserTier = Field(description="The tier")
    amount: int = Field(description="Dollars a month that give it")


class SponsorInfo(BaseModel):
    enabled: bool = Field(description="Whether a sponsorship gives a tier on this server")
    account: str = Field(description="The GitHub account to sponsor")
    url: str = Field(description="Where to become a sponsor")
    steps: list[SponsorStep] = Field(description="The tiers a sponsorship gives, lowest first")


class GithubLoginInfo(BaseModel):
    enabled: bool = Field(description="Whether users can sign in with GitHub on this server")


class GithubSignIn(BaseModel):
    url: str = Field(description="Where to sign in to GitHub")


class GithubConnectRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200, description="The code GitHub came back with")
    state: str = Field(min_length=1, max_length=2000, description="The state it came back with")
