"""Parallel research assignments with a shared parent budget and cited findings."""

import asyncio
from datetime import timedelta
from typing import Annotated

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from orbit_kernel.budgets import (
        BudgetExceeded,
        ResourceUsage,
        WorkflowBudget,
        reserve_child,
    )
    from orbit_schemas import NonBlank, TaskSpec
    from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Assignment(Contract):
    task: TaskSpec
    budget: WorkflowBudget


class ResearchBatch(Contract):
    budget: WorkflowBudget
    assignments: Annotated[list[Assignment], Field(min_length=1)]


class Finding(Contract):
    claim: NonBlank
    source: HttpUrl
    excerpt: NonBlank


class ResearchResult(Contract):
    findings: Annotated[list[Finding], Field(min_length=1)]


class ResearchReport(Contract):
    sections: list[ResearchResult]
    reserved: ResourceUsage


@workflow.defn(name="orbit.research.child.v1")
class ResearchChild:
    @workflow.run
    async def run(self, assignment: Assignment) -> ResearchResult:
        result: ResearchResult = await workflow.execute_activity(
            "orbit.research.collect.v1",
            assignment,
            result_type=ResearchResult,
            schedule_to_close_timeout=timedelta(
                milliseconds=assignment.budget.wall_time_ms
            ),
            heartbeat_timeout=timedelta(
                milliseconds=min(10000, assignment.budget.wall_time_ms)
            ),
            cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        return result


@workflow.defn(name="orbit.research.batch.v1")
class ResearchSupervisor:
    @workflow.run
    async def run(self, batch: ResearchBatch) -> ResearchReport:
        reserved = ResourceUsage(steps=0, tokens=0, cost_microusd=0, tool_calls=0)
        elapsed_ms = (workflow.now() - workflow.info().start_time) // timedelta(
            milliseconds=1
        )
        try:
            for assignment in batch.assignments:
                if assignment.budget.steps < 1:
                    raise BudgetExceeded("steps")
                reserved = reserve_child(
                    batch.budget, reserved, assignment.budget, elapsed_ms
                )
        except BudgetExceeded as exc:
            raise ApplicationError(
                exc.dimension, type="BudgetExceeded", non_retryable=True
            ) from exc

        children = [
            asyncio.create_task(
                workflow.execute_child_workflow(
                    ResearchChild.run,
                    assignment,
                    id=f"{workflow.info().run_id}/research/{index}",
                    execution_timeout=timedelta(
                        milliseconds=assignment.budget.wall_time_ms
                    ),
                    cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
            )
            for index, assignment in enumerate(batch.assignments)
        ]
        try:
            sections = await asyncio.wait_for(
                asyncio.gather(*children),
                (batch.budget.wall_time_ms - elapsed_ms) / 1000,
            )
        except TimeoutError as exc:
            raise ApplicationError(
                "wall_time_ms", type="BudgetExceeded", non_retryable=True
            ) from exc
        finally:
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
        return ResearchReport(sections=sections, reserved=reserved)
