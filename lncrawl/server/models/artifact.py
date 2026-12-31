from pydantic import BaseModel, Field

from ...dao import OutputFormat
from ...enums import UserTier


class FormatAccess(BaseModel):
    format: OutputFormat = Field(description="The output format")
    needs: UserTier | None = Field(
        description="The lowest tier that has it, or nothing when the current user has it"
    )
