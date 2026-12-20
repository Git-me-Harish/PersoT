import pytest
from orbit_schemas import Plan, PlanStep, TaskSpec
from pydantic import ValidationError


def step(name: str, *dependencies: str) -> PlanStep:
    task = TaskSpec(goal=name, origin="chat", acceptance_criteria=["Result verified"])
    return PlanStep(id=name, agent_type="research", task=task, depends_on=list(dependencies))


def test_independent_workers_can_join_before_writer() -> None:
    plan = Plan(steps=[step("write", "a", "b"), step("a"), step("b")])
    assert Plan.model_validate_json(plan.model_dump_json()) == plan


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [step("a"), step("a")],
        [step("a", "missing")],
        [step("a", "a")],
        [step("free"), step("a", "b"), step("b", "a")],
        [step("a"), step("b", "a", "a")],
    ],
)
def test_invalid_plan_is_rejected(steps: list[PlanStep]) -> None:
    with pytest.raises(ValidationError):
        Plan(steps=steps)
