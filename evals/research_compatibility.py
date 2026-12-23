"""Run three real Temporal children with a credential-free research activity."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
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
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


async def verify(directory: Path) -> None:
    active: set[str] = set()
    all_started = asyncio.Event()
    cleaning: set[str] = set()
    release = asyncio.Event()
    hold_resources = False

    @activity.defn(name="orbit.research.collect.v1")
    async def collect(assignment: Assignment) -> ResearchResult:
        active.add(activity.info().workflow_id or "")
        if len(active) == 3:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), 10)
        topic = assignment.task.goal
        if hold_resources:
            resource = directory / topic
            try:
                with resource.open("x") as handle:
                    handle.write(topic)
                    while True:
                        activity.heartbeat()
                        await asyncio.sleep(0.1)
            finally:
                cleaning.add(topic)
                await release.wait()
                resource.unlink()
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

        active.clear()
        all_started.clear()
        hold_resources = True
        handle = await env.client.start_workflow(
            ResearchSupervisor.run,
            ResearchBatch(budget=parent, assignments=assignments),
            id=str(uuid4()),
            task_queue=queue,
        )
        topics = {assignment.task.goal for assignment in assignments}
        try:
            async with asyncio.timeout(15):
                while {path.name for path in directory.iterdir()} != topics:
                    await asyncio.sleep(0.1)
            await handle.cancel()
            async with asyncio.timeout(15):
                while cleaning != topics:
                    await asyncio.sleep(0.1)
            assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING
        finally:
            release.set()
        try:
            await handle.result()
        except WorkflowFailureError as exc:
            assert isinstance(exc.cause, CancelledError)
        else:
            raise AssertionError("Cancelled batch returned a report")
        assert not list(directory.iterdir())
        for child_id in active:
            info = await env.client.get_workflow_handle(child_id).describe()
            assert info.status == WorkflowExecutionStatus.CANCELED


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(asyncio.wait_for(verify(Path(directory)), 120))
