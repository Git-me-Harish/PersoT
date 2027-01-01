"""Routing contracts carried in Temporal history with the accepted task."""

from typing import Annotated, Literal

from orbit_schemas import NonBlank
from pydantic import BaseModel, ConfigDict, Field


class SpecialistRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
    version: Annotated[int, Field(gt=0)]
    workflow: NonBlank
    kind: Literal["collector", "writer"]
    concurrency: Annotated[int, Field(gt=0)]


Routes = dict[str, SpecialistRoute]
