from pydantic import AnyHttpUrl, BaseModel, Field


class OpenLinkRequest(BaseModel):
    url: AnyHttpUrl = Field(description="The address of a web page")
