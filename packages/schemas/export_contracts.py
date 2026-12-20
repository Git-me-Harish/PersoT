"""Export the public contracts together so references share one definition table."""

import json
from pathlib import Path

from orbit_schemas import Plan, TaskSpec
from orbit_schemas.decisions import Decision
from orbit_schemas.events import AgentEvent
from pydantic import BaseModel, ConfigDict


class OrbitContracts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: TaskSpec
    plan: Plan
    decision: Decision
    event: AgentEvent


if __name__ == "__main__":
    path = Path(__file__).parent / "generated" / "contracts.schema.json"
    path.parent.mkdir(exist_ok=True)
    schema = OrbitContracts.model_json_schema(by_alias=True)
    path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8", newline="\n")
