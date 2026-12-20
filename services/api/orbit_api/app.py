"""Single-operator HTTP intake for the durable planning stage."""

import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import FastAPI, Header, HTTPException, Response
from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import NonBlank, TaskSpec
from orbit_workflows.planning import PlanningInput, PlanningResult, PlanningWorkflow
from pydantic import BaseModel, ConfigDict, Field
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

RPC_TIMEOUT = timedelta(seconds=5)
DEV_BUDGET = WorkflowBudget(
    steps=8, tokens=0, cost_microusd=0, tool_calls=0, wall_time_ms=300000
)


class TextTask(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    text: NonBlank
    acceptance_criteria: Annotated[list[NonBlank], Field(min_length=1)]


class Receipt(BaseModel):
    id: UUID


class PlanningStatus(Receipt):
    status: Literal["planning", "planned", "failed", "cancelled", "timed_out"]
    run_id: str
    planning_result: PlanningResult | None = None


def create_app(
    client: Client | None = None, *, queue: str = "orbit-planning"
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal client
        if client is None:
            client = await Client.connect(
                os.getenv("ORBIT_TEMPORAL_ADDRESS", "localhost:7233"),
                data_converter=pydantic_data_converter,
            )
        yield

    app = FastAPI(title="Orbit task intake", lifespan=lifespan)

    def runtime() -> Client:
        if client is None:
            raise HTTPException(503, "Temporal is unavailable")
        return client

    @app.post("/v1/tasks", status_code=202)
    async def submit(
        body: TaskSpec | TextTask,
        response: Response,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=200)
        ],
    ) -> Receipt:
        if not idempotency_key.strip():
            raise HTTPException(
                422, "Idempotency-Key must contain a non-space character"
            )
        task = (
            body
            if isinstance(body, TaskSpec)
            else TaskSpec(
                goal=body.text,
                origin="chat",
                acceptance_criteria=body.acceptance_criteria,
            )
        )
        task_id = uuid5(NAMESPACE_URL, f"urn:persot:task-intake:v1:{idempotency_key}")
        digest = hashlib.sha256(task.model_dump_json().encode()).hexdigest()
        inputs = PlanningInput(
            task=task,
            budget=DEV_BUDGET,
            max_tokens_per_call=0,
            max_cost_microusd_per_call=0,
        )
        service = runtime()
        try:
            try:
                await service.start_workflow(
                    PlanningWorkflow.run,
                    inputs,
                    id=str(task_id),
                    task_queue=queue,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    execution_timeout=timedelta(
                        milliseconds=inputs.budget.wall_time_ms
                    ),
                    memo={"orbit_request_digest": digest},
                    rpc_timeout=RPC_TIMEOUT,
                )
            except WorkflowAlreadyStartedError:
                existing = await service.get_workflow_handle(str(task_id)).describe(
                    rpc_timeout=RPC_TIMEOUT
                )
                if (
                    await existing.memo_value(
                        "orbit_request_digest", None, type_hint=str
                    )
                    != digest
                ):
                    raise HTTPException(
                        409, "Idempotency-Key already used for a different task"
                    ) from None
        except RPCError as exc:
            raise HTTPException(
                503, "Temporal is unavailable; retry with the same Idempotency-Key"
            ) from exc
        response.headers["Location"] = f"/v1/tasks/{task_id}"
        return Receipt(id=task_id)

    @app.get("/v1/tasks/{task_id}")
    async def lookup(task_id: UUID) -> PlanningStatus:
        handle = runtime().get_workflow_handle_for(PlanningWorkflow.run, str(task_id))
        try:
            desc = await handle.describe(rpc_timeout=RPC_TIMEOUT)
            if desc.workflow_type != "orbit.plan.v1":
                raise HTTPException(404, "Unknown task")
            if desc.status == WorkflowExecutionStatus.COMPLETED:
                return PlanningStatus(
                    id=task_id,
                    run_id=desc.run_id,
                    status="planned",
                    planning_result=await handle.result(rpc_timeout=RPC_TIMEOUT),
                )
            if desc.status == WorkflowExecutionStatus.RUNNING:
                return PlanningStatus(id=task_id, run_id=desc.run_id, status="planning")
            if desc.status == WorkflowExecutionStatus.TIMED_OUT:
                return PlanningStatus(
                    id=task_id, run_id=desc.run_id, status="timed_out"
                )
            if desc.status == WorkflowExecutionStatus.CANCELED:
                return PlanningStatus(
                    id=task_id, run_id=desc.run_id, status="cancelled"
                )
            return PlanningStatus(id=task_id, run_id=desc.run_id, status="failed")
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise HTTPException(404, "Unknown task") from exc
            raise HTTPException(503, "Temporal is unavailable") from exc

    return app
