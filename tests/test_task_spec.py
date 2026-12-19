import pytest
from pydantic import ValidationError

from orbit_schemas import TaskSpec


def test_acceptance_criteria_survive_json_round_trip() -> None:
    spec = TaskSpec(goal=" Hold a seat ", origin="chat", acceptance_criteria=[" One hold exists "])
    assert spec.goal == "Hold a seat"
    assert spec.acceptance_criteria == ["One hold exists"]
    assert TaskSpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize("criteria", [None, [], ["   "], [42], "booked"])
def test_invalid_criteria_are_rejected(criteria: object) -> None:
    with pytest.raises(ValidationError):
        TaskSpec.model_validate({"goal": "Hold a seat", "origin": "chat", "acceptance_criteria": criteria})


def test_missing_criteria_are_rejected() -> None:
    with pytest.raises(ValidationError):
        TaskSpec.model_validate({"goal": "Hold a seat", "origin": "chat"})
