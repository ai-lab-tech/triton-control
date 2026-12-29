from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, PositiveInt, StringConstraints

from app.schemas.serving_metadata import Name


class AccessGroupRequest(BaseModel):
    use_case: Name | None = None
    serving_ids: set[str] = Field(default_factory=set)
    endpoints: dict[Name, Literal["team"]] = Field(default_factory=dict)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    user_ids: set[PositiveInt] = Field(default_factory=set)
    instance_ids: set[PositiveInt] = Field(default_factory=set)


class AccessGroupUpdate(AccessGroupRequest):
    revision: PositiveInt
    user_ids: set[PositiveInt] = Field()
    instance_ids: set[PositiveInt] = Field()


class AccessGroupDTO(AccessGroupUpdate):
    id: UUID


class AccessGroupInstanceOption(BaseModel):
    id: int | str
    name: str
