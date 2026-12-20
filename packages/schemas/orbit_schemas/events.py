"""Versioned agent events shared by the workflow publisher and UI."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from . import NonBlank

AgentState = Literal[
    "created", "planning", "running", "waiting_on_user", "waiting_on_event",
    "verifying", "completed", "paused", "failed", "cancelled", "budget_exceeded",
]


class Bounds(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    x: int
    y: int
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class AgentEventBase(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", serialize_by_alias=True)

    task_id: UUID
    agent_id: UUID
    sequence: Annotated[int, Field(gt=0, le=9_007_199_254_740_991)]
    occurred_at: AwareDatetime


class AgentStateEvent(AgentEventBase):
    event_schema: Literal["orbit.agent.state/v1"] = Field(alias="schema")
    state: AgentState


class AgentActionEvent(AgentEventBase):
    event_schema: Literal["orbit.agent.action/v1"] = Field(alias="schema")
    action: NonBlank
    target_bounds: Bounds
    intent_text: NonBlank
    eta_ms: Annotated[int, Field(ge=0)]


AgentEvent = Annotated[AgentStateEvent | AgentActionEvent, Field(discriminator="event_schema")]
event_adapter = TypeAdapter[AgentEvent](AgentEvent)
