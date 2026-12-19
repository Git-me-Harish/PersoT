"""Shared task contracts for the Orbit API and runtime."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TaskSpec(BaseModel):
    """A task must have an explicit goal and verifiable completion criteria."""

    model_config = ConfigDict(extra="forbid", strict=True)

    goal: NonBlank
    origin: Literal["chat", "trigger", "watcher"]
    acceptance_criteria: Annotated[list[NonBlank], Field(min_length=1)]
