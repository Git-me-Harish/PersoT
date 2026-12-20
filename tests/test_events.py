import json

import pytest
from orbit_schemas.events import AgentActionEvent, event_adapter
from pydantic import ValidationError

ACTION = {
    "schema": "orbit.agent.action/v1",
    "task_id": "4738066e-6c95-4679-b6e9-7dda7ccd9791",
    "agent_id": "ec37b72c-c9a2-4e89-b7cd-ac1fd0c1ea55",
    "sequence": 1,
    "occurred_at": "2026-12-20T10:00:00Z",
    "action": "point",
    "target_bounds": {"x": -40, "y": 0, "width": 20, "height": 10},
    "intent_text": "Point at the selected seat",
    "eta_ms": 0,
}


def test_event_alias_round_trip() -> None:
    event = event_adapter.validate_json(json.dumps(ACTION))
    assert isinstance(event, AgentActionEvent)
    assert json.loads(event_adapter.dump_json(event)) == ACTION


@pytest.mark.parametrize("change", [
    {"schema": "orbit.agent.action/v2"}, {"sequence": 0}, {"sequence": 2**53},
    {"occurred_at": "2026-12-20T10:00:00"}, {"agent_id": "bad"}, {"eta_ms": -1},
    {"target_bounds": {"x": 0, "y": 0, "width": 0, "height": 1}},
    {"schema": "orbit.agent.state/v1", "state": "running"},
])
def test_invalid_event_is_rejected(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        event_adapter.validate_json(json.dumps({**ACTION, **change}))


def test_state_event_requires_known_lifecycle_state() -> None:
    data = {k: ACTION[k] for k in ("task_id", "agent_id", "sequence", "occurred_at")}
    data.update({"schema": "orbit.agent.state/v1", "state": "waiting_on_user"})
    event_adapter.validate_json(json.dumps(data))
    with pytest.raises(ValidationError):
        event_adapter.validate_json(json.dumps({**data, "state": "unknown"}))
