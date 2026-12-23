"""Immutable accounting for bounded workflow dispatch. All money is in micro-USD."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Count = Annotated[int, Field(ge=0)]
BudgetDimension = Literal[
    "steps", "tokens", "cost_microusd", "tool_calls", "wall_time_ms"
]


class ResourceUsage(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    steps: Count
    tokens: Count
    cost_microusd: Count
    tool_calls: Count


class WorkflowBudget(ResourceUsage):
    wall_time_ms: Annotated[int, Field(gt=0)]


class BudgetExceeded(Exception):
    def __init__(self, dimension: BudgetDimension) -> None:
        self.dimension = dimension
        super().__init__(f"Workflow budget exceeded: {dimension}")


def reserve_step(
    limits: WorkflowBudget,
    used: ResourceUsage,
    *,
    tokens: int,
    cost_microusd: int,
    tool_calls: int,
    elapsed_ms: int,
) -> ResourceUsage:
    """Charge one step and its upper bounds before dispatch, using workflow time."""
    reservation = ResourceUsage(
        steps=1, tokens=tokens, cost_microusd=cost_microusd, tool_calls=tool_calls
    )
    return _reserve(limits, used, reservation, elapsed_ms)


def reserve_child(
    limits: WorkflowBudget, used: ResourceUsage, child: WorkflowBudget, elapsed_ms: int
) -> ResourceUsage:
    """Commit the full child allocation before starting its workflow."""
    total = _reserve(limits, used, child, elapsed_ms)
    if child.wall_time_ms > limits.wall_time_ms - elapsed_ms:
        raise BudgetExceeded("wall_time_ms")
    return total


def _reserve(
    limits: WorkflowBudget,
    used: ResourceUsage,
    reservation: ResourceUsage,
    elapsed_ms: int,
) -> ResourceUsage:
    if type(elapsed_ms) is not int or elapsed_ms < 0:
        raise ValueError("Elapsed time must be a non-negative integer")
    if elapsed_ms >= limits.wall_time_ms:
        raise BudgetExceeded("wall_time_ms")
    total = ResourceUsage(
        steps=used.steps + reservation.steps,
        tokens=used.tokens + reservation.tokens,
        cost_microusd=used.cost_microusd + reservation.cost_microusd,
        tool_calls=used.tool_calls + reservation.tool_calls,
    )
    dimensions: tuple[BudgetDimension, ...] = (
        "steps",
        "tokens",
        "cost_microusd",
        "tool_calls",
    )
    for dimension in dimensions:
        if getattr(total, dimension) > getattr(limits, dimension):
            raise BudgetExceeded(dimension)
    return total
