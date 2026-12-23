"""Run three real Temporal children with a credential-free research activity."""

import asyncio
from uuid import uuid4

from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import TaskSpec
from orbit_workflows.research import (
    Assignment,
    Finding,
    ResearchBatch,
    ResearchChild,
    ResearchResult,
    ResearchSupervisor,
)
from pydantic import HttpUrl
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


async def verify() -> None:
    active: set[str] = set()
    all_started = asyncio.Event()

    @activity.defn(name="orbit.research.collect.v1")
    async def collect(assignment: Assignment) -> ResearchResult:
        active.add(activity.info().workflow_id or "")
        if len(active) == 3:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), 10)
        topic = assignment.task.goal
        return ResearchResult(
            findings=[
                Finding(
                    claim=topic,
                    source=HttpUrl(f"https://example.org/{topic}"),
                    excerpt=f"Evidence for {topic}",
                )
            ]
        )

    child = WorkflowBudget(
        steps=1, tokens=4, cost_microusd=3, tool_calls=1, wall_time_ms=30000
    )
    assignments = [
        Assignment(
            task=TaskSpec(
                goal=topic, origin="chat", acceptance_criteria=["Cite source"]
            ),
            budget=child,
        )
        for topic in ("rail", "air", "bus")
    ]
    parent = WorkflowBudget(
        steps=3, tokens=12, cost_microusd=9, tool_calls=3, wall_time_ms=60000
    )
    queue = str(uuid4())
    async with (
        await WorkflowEnvironment.start_local(
            data_converter=pydantic_data_converter
        ) as env,
        Worker(
            env.client,
            task_queue=queue,
            workflows=[ResearchSupervisor, ResearchChild],
            activities=[collect],
        ),
    ):
        for budget in [parent.model_copy(update={"tokens": 11}), parent]:
            try:
                report = await env.client.execute_workflow(
                    ResearchSupervisor.run,
                    ResearchBatch(budget=budget, assignments=assignments),
                    id=str(uuid4()),
                    task_queue=queue,
                )
            except WorkflowFailureError as exc:
                assert budget.tokens == 11 and isinstance(exc.cause, ApplicationError)
                assert exc.cause.type == "BudgetExceeded" and not active
            else:
                assert budget == parent and len(active) == 3
                assert report.reserved.tokens == 12
                assert [
                    str(section.findings[0].source) for section in report.sections
                ] == [
                    "https://example.org/rail",
                    "https://example.org/air",
                    "https://example.org/bus",
                ]


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(), 120))
