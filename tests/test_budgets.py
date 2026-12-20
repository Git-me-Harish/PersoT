import pytest
from orbit_kernel.budgets import (
    BudgetExceeded,
    ResourceUsage,
    WorkflowBudget,
    reserve_step,
)
from pydantic import ValidationError

FRESH = ResourceUsage(steps=0, tokens=0, cost_microusd=0, tool_calls=0)
LIMIT = WorkflowBudget(
    steps=1, tokens=20, cost_microusd=10, tool_calls=1, wall_time_ms=500
)


def test_exact_limit_is_allowed_and_next_step_stops() -> None:
    used = reserve_step(
        LIMIT, FRESH, tokens=20, cost_microusd=10, tool_calls=1, elapsed_ms=499
    )
    assert used == ResourceUsage(steps=1, tokens=20, cost_microusd=10, tool_calls=1)
    with pytest.raises(BudgetExceeded) as error:
        reserve_step(
            LIMIT, used, tokens=0, cost_microusd=0, tool_calls=0, elapsed_ms=499
        )
    assert error.value.dimension == "steps"


@pytest.mark.parametrize(
    ("tokens", "cost", "calls", "elapsed", "dimension"),
    [
        (21, 0, 0, 0, "tokens"),
        (0, 11, 0, 0, "cost_microusd"),
        (0, 0, 2, 0, "tool_calls"),
        (0, 0, 0, 500, "wall_time_ms"),
    ],
)
def test_rejected_reservation_preserves_checkpoint(
    tokens: int,
    cost: int,
    calls: int,
    elapsed: int,
    dimension: str,
) -> None:
    snapshot = FRESH.model_dump_json()
    with pytest.raises(BudgetExceeded) as error:
        reserve_step(
            LIMIT,
            FRESH,
            tokens=tokens,
            cost_microusd=cost,
            tool_calls=calls,
            elapsed_ms=elapsed,
        )
    assert error.value.dimension == dimension
    assert FRESH.model_dump_json() == snapshot


def test_negative_charge_cannot_create_credit() -> None:
    with pytest.raises(ValidationError):
        reserve_step(
            LIMIT, FRESH, tokens=-1, cost_microusd=0, tool_calls=0, elapsed_ms=0
        )


def test_replaying_a_checkpoint_reproduces_the_same_charge() -> None:
    saved = ResourceUsage.model_validate_json(FRESH.model_dump_json())
    assert reserve_step(
        LIMIT, saved, tokens=1, cost_microusd=5, tool_calls=0, elapsed_ms=1
    ) == (
        reserve_step(
            LIMIT, FRESH, tokens=1, cost_microusd=5, tool_calls=0, elapsed_ms=1
        )
    )
