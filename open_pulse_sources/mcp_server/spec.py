"""Transport-independent description of one bounded source tool."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field


class ToolSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[BaseModel, Any], Awaitable[Any]] = Field(exclude=True)
    tags: set[str] = Field(default_factory=set)
    returns_envelope: bool = False
