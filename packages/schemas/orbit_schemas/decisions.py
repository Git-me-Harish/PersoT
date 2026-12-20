"""Structured decisions returned by the model before policy evaluation."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from . import NonBlank, Plan, TaskSpec


class DecisionPayload(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class CallTool(DecisionPayload):
    kind: Literal["call_tool"]
    tool: NonBlank
    arguments: dict[str, JsonValue]


class SpawnAgent(DecisionPayload):
    kind: Literal["spawn_agent"]
    agent_type: NonBlank
    task: TaskSpec


class AskUser(DecisionPayload):
    kind: Literal["ask_user"]
    question: NonBlank


class UpdatePlan(DecisionPayload):
    kind: Literal["update_plan"]
    plan: Plan


class Finish(DecisionPayload):
    kind: Literal["finish"]
    result: JsonValue


class Fail(DecisionPayload):
    kind: Literal["fail"]
    reason: NonBlank


Decision = Annotated[
    CallTool | SpawnAgent | AskUser | UpdatePlan | Finish | Fail,
    Field(discriminator="kind"),
]
decision_adapter = TypeAdapter[Decision](Decision)
