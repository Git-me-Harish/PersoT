"""Shared task contracts for the Orbit API and runtime."""
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TaskSpec(BaseModel):
    """A task must have an explicit goal and verifiable completion criteria."""

    model_config = ConfigDict(extra="forbid", strict=True)

    goal: NonBlank
    origin: Literal["chat", "trigger", "watcher"]
    acceptance_criteria: Annotated[list[NonBlank], Field(min_length=1)]


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: NonBlank
    agent_type: NonBlank
    task: TaskSpec
    depends_on: list[NonBlank] = Field(default_factory=list)


class Plan(BaseModel):
    """A validated dependency graph. Input order need not be execution order."""

    model_config = ConfigDict(extra="forbid", strict=True)

    steps: Annotated[list[PlanStep], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_dependencies(self) -> Self:
        graph = {step.id: step.depends_on for step in self.steps}
        if len(graph) != len(self.steps):
            raise ValueError("Step IDs must be unique")
        for step_id, dependencies in graph.items():
            if len(dependencies) != len(set(dependencies)):
                raise ValueError(f"Duplicate dependency on step {step_id}")
            unknown = set(dependencies).difference(graph)
            if unknown:
                raise ValueError(f"Unknown dependencies on step {step_id}: {sorted(unknown)}")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("Plan dependencies contain a cycle") from exc
        return self
