import pytest
from orbit_schemas.decisions import decision_adapter
from pydantic import ValidationError

TASK = {"goal": "Read a fixture", "origin": "chat", "acceptance_criteria": ["Fixture read"]}


@pytest.mark.parametrize("payload", [
    {"kind": "call_tool", "tool": "fixtures.read", "arguments": {"ids": [1]}},
    {"kind": "spawn_agent", "agent_type": "research", "task": TASK},
    {"kind": "ask_user", "question": "Which date?"},
    {"kind": "update_plan", "plan": {"steps": [{"id": "a", "agent_type": "research", "task": TASK}]}},
    {"kind": "finish", "result": {"verified": True}},
    {"kind": "fail", "reason": "Fixture missing"},
])
def test_decision_round_trip(payload: dict[str, object]) -> None:
    decision = decision_adapter.validate_python(payload)
    assert decision_adapter.validate_json(decision_adapter.dump_json(decision)) == decision


@pytest.mark.parametrize("payload", [
    "call fixtures.read",
    {"kind": "execute", "command": "read"},
    {"kind": "call_tool", "arguments": {}},
    {"kind": "call_tool", "tool": "fixtures.read", "arguments": {}, "approved": True},
    {"kind": "update_plan", "plan": {"steps": []}},
])
def test_invalid_decision_rejected(payload: object) -> None:
    with pytest.raises(ValidationError):
        decision_adapter.validate_python(payload)
