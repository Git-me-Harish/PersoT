"""Parallel research assignments with a shared parent budget and cited findings."""

import asyncio
from contextlib import nullcontext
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
    from orbit_schemas import NonBlank, Plan, TaskSpec
    from pydantic import BaseModel, ConfigDict, Field, HttpUrl

    from .routes import Routes


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Finding(Contract):
    claim: NonBlank
    source: HttpUrl
    excerpt: NonBlank


class CitedPassage(Contract):
    source_number: int
    excerpt: NonBlank


class EvidenceSection(Contract):
    step_id: NonBlank
    goal: NonBlank
    passages: list[CitedPassage]


class CitedReport(Contract):
    title: NonBlank
    evidence: list[EvidenceSection]
    sources: list[HttpUrl]


class ResearchResult(Contract):
    findings: Annotated[list[Finding], Field(min_length=1)]
    document: CitedReport | None = None


class Assignment(Contract):
    task: TaskSpec
    budget: WorkflowBudget
    collection_queue: NonBlank | None = None
    prior_results: dict[str, ResearchResult] = Field(default_factory=dict)
    prior_goals: dict[str, NonBlank] = Field(default_factory=dict)


class ResearchBatch(Contract):
    budget: WorkflowBudget
    assignments: Annotated[list[Assignment], Field(min_length=1)]
    plan: Plan | None = None
    routes: Routes | None = None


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
            task_queue=assignment.collection_queue,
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


@workflow.defn(name="orbit.research.writer.v1")
class ResearchWriter:
    @workflow.run
    async def run(self, assignment: Assignment) -> ResearchResult:
        if (
            not assignment.prior_results
            or assignment.prior_results.keys() != assignment.prior_goals.keys()
            or assignment.budget.steps < 1
        ):
            raise ApplicationError(
                "Writer requires predecessor evidence and a step allocation",
                type="InvalidRoute",
                non_retryable=True,
            )
        sources: dict[HttpUrl, int] = {}
        evidence: list[EvidenceSection] = []
        findings: dict[tuple[HttpUrl, str], Finding] = {}
        for step_id in sorted(assignment.prior_results):
            result = assignment.prior_results[step_id]
            passages: dict[tuple[HttpUrl, str], CitedPassage] = {}
            for finding in result.findings:
                number = sources.setdefault(finding.source, len(sources) + 1)
                key = (finding.source, finding.excerpt)
                passages[key] = CitedPassage(
                    source_number=number, excerpt=finding.excerpt
                )
                findings.setdefault(
                    key,
                    Finding(
                        claim=finding.excerpt,
                        source=finding.source,
                        excerpt=finding.excerpt,
                    ),
                )
            evidence.append(
                EvidenceSection(
                    step_id=step_id,
                    goal=assignment.prior_goals[step_id],
                    passages=list(passages.values()),
                )
            )
        return ResearchResult(
            findings=list(findings.values()),
            document=CitedReport(
                title=assignment.task.goal, evidence=evidence, sources=list(sources)
            ),
        )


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

        children: list[asyncio.Task[ResearchResult]] = []
        indices: dict[str, int] = {}
        lanes = {
            name: asyncio.Semaphore(route.concurrency)
            for name, route in (batch.routes or {}).items()
        }
        writer_steps: set[str] = set()
        if batch.plan is not None:
            steps = batch.plan.steps
            if batch.routes is None:
                supported = {"research"}
                if any(
                    step.agent_type == "writer" for step in steps
                ) and workflow.patched("research-writer-v1"):
                    supported.add("writer")
                writers = {"writer"}
            else:
                supported = set(batch.routes)
                writers = {
                    name
                    for name, route in batch.routes.items()
                    if route.kind == "writer"
                }
            writer_steps = {step.id for step in steps if step.agent_type in writers}
            if len(steps) != len(batch.assignments) or any(
                step.agent_type not in supported
                or (step.id in writer_steps and not step.depends_on)
                or step.task != assignment.task
                for step, assignment in zip(steps, batch.assignments)
            ):
                raise ApplicationError(
                    "Unsupported plan assignment",
                    type="InvalidRoute",
                    non_retryable=True,
                )
            indices = {step.id: index for index, step in enumerate(steps)}

        async def dispatch(index: int, assignment: Assignment) -> ResearchResult:
            child_name = "orbit.research.child.v1"
            lane = None
            if batch.plan is not None:
                step = batch.plan.steps[index]
                if step.id in writer_steps:
                    child_name = "orbit.research.writer.v1"
                    assignment = assignment.model_copy(
                        update={
                            "prior_goals": {
                                dep: batch.plan.steps[indices[dep]].task.goal
                                for dep in batch.plan.steps[index].depends_on
                            }
                        }
                    )
                prior = {
                    dep: await asyncio.shield(children[indices[dep]])
                    for dep in batch.plan.steps[index].depends_on
                }
                assignment = assignment.model_copy(update={"prior_results": prior})
                if batch.routes is not None:
                    child_name = batch.routes[step.agent_type].workflow
                    lane = lanes[step.agent_type]
            async with lane if lane is not None else nullcontext():
                result: ResearchResult = await workflow.execute_child_workflow(
                    child_name,
                    assignment,
                    result_type=ResearchResult,
                    id=f"{workflow.info().run_id}/research/{index}",
                    execution_timeout=timedelta(
                        milliseconds=assignment.budget.wall_time_ms
                    ),
                    cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
            return result

        for index, assignment in enumerate(batch.assignments):
            children.append(asyncio.create_task(dispatch(index, assignment)))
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
