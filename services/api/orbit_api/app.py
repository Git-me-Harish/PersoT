"""Single-operator HTTP intake for the durable planning stage."""

import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import FastAPI, Header, HTTPException, Response
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import NonBlank, TaskSpec
from orbit_workflows.planning import PlanningInput, PlanningResult, PlanningWorkflow
from pydantic import BaseModel, ConfigDict, Field
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from .registry import SpecialistRegistry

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
    status: Literal[
        "planning", "planned", "researched", "failed", "cancelled", "timed_out"
    ]
    run_id: str
    planning_result: PlanningResult | None = None


async def task_trace_context(client: Client, task_id: UUID) -> Context | None:
    """Restore the context from the original accepted task on a trusted worker."""
    description = await client.get_workflow_handle(str(task_id)).describe(
        rpc_timeout=RPC_TIMEOUT
    )
    parent = await description.memo_value("orbit_traceparent", None, type_hint=str)
    if description.workflow_type != "orbit.plan.v1" or not parent:
        return None
    return TraceContextTextMapPropagator().extract({"traceparent": parent})


def create_app(
    client: Client | None = None,
    *,
    queue: str = "orbit-planning",
    tracer: trace.Tracer | None = None,
    task_budget: WorkflowBudget = DEV_BUDGET,
    planner_tokens_per_call: int = 0,
    planner_queue: str | None = None,
    planner_cost_microusd_per_call: int = 0,
    research_allocation: WorkflowBudget | None = None,
    collection_queue: str | None = None,
    specialist_directory: Path | None = None,
) -> FastAPI:
    registry = (
        SpecialistRegistry(
            specialist_directory or files(__package__).joinpath("agents")
        )
        if research_allocation is not None
        else None
    )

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
    intake_tracer = tracer if tracer is not None else trace.get_tracer("orbit.api")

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
            budget=task_budget,
            research_allocation=research_allocation,
            collection_queue=collection_queue,
            routes=registry.snapshot() if registry else None,
            max_tokens_per_call=planner_tokens_per_call,
            planner_queue=planner_queue,
            max_cost_microusd_per_call=planner_cost_microusd_per_call,
        )
        with intake_tracer.start_as_current_span(
            "orbit.task.submit",
            attributes={"orbit.task_id": str(task_id)},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                outcome = await start_planning(task_id, digest, inputs)
            except HTTPException as exc:
                span.set_attribute(
                    "orbit.outcome",
                    "conflict" if exc.status_code == 409 else "unavailable",
                )
                raise
            span.set_attribute("orbit.outcome", outcome)
        response.headers["Location"] = f"/v1/tasks/{task_id}"
        return Receipt(id=task_id)

    async def start_planning(task_id: UUID, digest: str, inputs: PlanningInput) -> str:
        service = runtime()
        carrier: dict[str, str] = {}
        TraceContextTextMapPropagator().inject(carrier)
        memo = {"orbit_request_digest": digest}
        if "traceparent" in carrier:
            memo["orbit_traceparent"] = carrier["traceparent"]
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
                    memo=memo,
                    rpc_timeout=RPC_TIMEOUT,
                )
                return "accepted"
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
                parent = await existing.memo_value(
                    "orbit_traceparent", None, type_hint=str
                )
                if parent:
                    original = trace.get_current_span(
                        TraceContextTextMapPropagator().extract({"traceparent": parent})
                    ).get_span_context()
                    if original.is_valid:
                        trace.get_current_span().add_link(original)
                return "replayed"
        except RPCError as exc:
            raise HTTPException(
                503, "Temporal is unavailable; retry with the same Idempotency-Key"
            ) from exc

    @app.get("/v1/tasks/{task_id}")
    async def lookup(task_id: UUID) -> PlanningStatus:
        handle = runtime().get_workflow_handle_for(PlanningWorkflow.run, str(task_id))
        try:
            desc = await handle.describe(rpc_timeout=RPC_TIMEOUT)
            if desc.workflow_type != "orbit.plan.v1":
                raise HTTPException(404, "Unknown task")
            if desc.status == WorkflowExecutionStatus.COMPLETED:
                result = await handle.result(rpc_timeout=RPC_TIMEOUT)
                return PlanningStatus(
                    id=task_id,
                    run_id=desc.run_id,
                    status="researched" if result.research is not None else "planned",
                    planning_result=result,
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
