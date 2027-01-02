"""Bounded planning stage. The activity adapter supplies a decision, never an executable callback."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from orbit_kernel.budgets import (
        BudgetExceeded,
        Count,
        ResourceUsage,
        WorkflowBudget,
        reserve_step,
    )
    from orbit_schemas import NonBlank, Plan, TaskSpec
    from orbit_schemas.decisions import AskUser, UpdatePlan, decision_adapter
    from pydantic import BaseModel, ConfigDict, ValidationError

    from .research import Assignment, ResearchBatch, ResearchReport, ResearchSupervisor
    from .routes import Routes


class PlanningInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    task: TaskSpec
    budget: WorkflowBudget
    max_tokens_per_call: Count
    max_cost_microusd_per_call: Count
    planner_queue: NonBlank | None = None
    research_allocation: WorkflowBudget | None = None
    routes: Routes | None = None
    collection_queue: NonBlank | None = None


class Exchange(BaseModel):
    question: NonBlank
    answer: NonBlank


class PlannerRequest(BaseModel):
    task: TaskSpec
    specialists: list[str] | None = None
    exchanges: list[Exchange]
    max_tokens: Count
    max_cost_microusd: Count


class PendingQuestion(BaseModel):
    number: int
    question: NonBlank


class PlanningResult(BaseModel):
    plan: Plan
    reserved: ResourceUsage
    research: ResearchReport | None = None


@workflow.defn(name="orbit.plan.v1")
class PlanningWorkflow:
    def __init__(self) -> None:
        self.pending: PendingQuestion | None = None
        self.answer: str | None = None

    @workflow.query
    def pending_question(self) -> PendingQuestion | None:
        return self.pending

    @workflow.signal
    def clarify(self, number: int, answer: str) -> None:
        if (
            self.pending
            and self.pending.number == number
            and self.answer is None
            and answer.strip()
        ):
            self.answer = answer.strip()

    @workflow.run
    async def run(self, inputs: PlanningInput) -> PlanningResult:
        deadline = workflow.info().start_time + timedelta(
            milliseconds=inputs.budget.wall_time_ms
        )
        reserved = ResourceUsage(steps=0, tokens=0, cost_microusd=0, tool_calls=0)
        exchanges: list[Exchange] = []

        def remaining() -> timedelta:
            left = deadline - workflow.now()
            if left <= timedelta():
                raise ApplicationError(
                    "wall_time_ms", type="BudgetExceeded", non_retryable=True
                )
            return left

        while True:
            left = remaining()
            elapsed_ms = inputs.budget.wall_time_ms - left // timedelta(milliseconds=1)
            try:
                reserved = reserve_step(
                    inputs.budget,
                    reserved,
                    tokens=inputs.max_tokens_per_call,
                    cost_microusd=inputs.max_cost_microusd_per_call,
                    tool_calls=0,
                    elapsed_ms=elapsed_ms,
                )
            except BudgetExceeded as exc:
                raise ApplicationError(
                    exc.dimension, type="BudgetExceeded", non_retryable=True
                ) from exc
            request = PlannerRequest(
                task=inputs.task,
                specialists=sorted(inputs.routes) if inputs.routes is not None else None,
                exchanges=exchanges,
                max_tokens=inputs.max_tokens_per_call,
                max_cost_microusd=inputs.max_cost_microusd_per_call,
            )
            raw = await workflow.execute_activity(
                "orbit.planner.decide.v1",
                request,
                task_queue=inputs.planner_queue,
                result_type=str,
                schedule_to_close_timeout=left,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
            remaining()
            try:
                decision = decision_adapter.validate_json(raw)
            except ValidationError as exc:
                raise ApplicationError(
                    "Invalid planner response",
                    type="InvalidDecision",
                    non_retryable=True,
                ) from exc
            if isinstance(decision, UpdatePlan):
                if inputs.research_allocation is not None:
                    writers = (
                        {"writer"}
                        if inputs.routes is None
                        else {
                            name
                            for name, route in inputs.routes.items()
                            if route.kind == "writer"
                        }
                    )
                    available = WorkflowBudget(
                        steps=inputs.budget.steps - reserved.steps,
                        tokens=inputs.budget.tokens - reserved.tokens,
                        cost_microusd=inputs.budget.cost_microusd
                        - reserved.cost_microusd,
                        tool_calls=inputs.budget.tool_calls - reserved.tool_calls,
                        wall_time_ms=max(1, remaining() // timedelta(milliseconds=1)),
                    )
                    research = await workflow.execute_child_workflow(
                        ResearchSupervisor.run,
                        ResearchBatch(
                            routes=inputs.routes,
                            plan=decision.plan,
                            budget=available,
                            assignments=[
                                Assignment(
                                    task=step.task,
                                    budget=WorkflowBudget(
                                        steps=1,
                                        tokens=0,
                                        cost_microusd=0,
                                        tool_calls=0,
                                        wall_time_ms=inputs.research_allocation.wall_time_ms,
                                    )
                                    if step.agent_type in writers
                                    else inputs.research_allocation,
                                    collection_queue=inputs.collection_queue,
                                )
                                for step in decision.plan.steps
                            ],
                        ),
                        id=f"{workflow.info().run_id}/research",
                        execution_timeout=remaining(),
                        cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                    )
                    return PlanningResult(
                        plan=decision.plan, reserved=reserved, research=research
                    )
                return PlanningResult(plan=decision.plan, reserved=reserved)
            if not isinstance(decision, AskUser):
                raise ApplicationError(
                    "Expected a plan or clarification",
                    type="InvalidDecision",
                    non_retryable=True,
                )
            self.pending = PendingQuestion(
                number=reserved.steps, question=decision.question
            )
            try:
                await workflow.wait_condition(
                    lambda: self.answer is not None, timeout=remaining()
                )
            except TimeoutError as exc:
                raise ApplicationError(
                    "wall_time_ms", type="BudgetExceeded", non_retryable=True
                ) from exc
            assert self.answer is not None
            exchanges.append(Exchange(question=decision.question, answer=self.answer))
            self.pending = None
            self.answer = None
