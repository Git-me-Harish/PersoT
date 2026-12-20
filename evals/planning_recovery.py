"""Exercise durable planning with a real Temporal service and a credential-free adapter."""

import asyncio
from uuid import uuid4

from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import Plan, PlanStep, TaskSpec
from orbit_schemas.decisions import AskUser, UpdatePlan
from orbit_workflows.planning import PlannerRequest, PlanningInput, PlanningWorkflow
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


class FixturePlanner:
    def __init__(self) -> None:
        self.calls = 0

    @activity.defn(name="orbit.planner.decide.v1")
    async def decide(self, request: PlannerRequest) -> str:
        self.calls += 1
        if not request.exchanges:
            return AskUser(kind="ask_user", question="Which day?").model_dump_json()
        assert request.exchanges[0].answer == "Friday"
        plan = Plan(
            steps=[PlanStep(id="search", agent_type="travel", task=request.task)]
        )
        return UpdatePlan(kind="update_plan", plan=plan).model_dump_json()


async def verify() -> None:
    planner = FixturePlanner()
    queue = f"planning-{uuid4()}"
    inputs = PlanningInput(
        task=TaskSpec(
            goal="Find a flight",
            origin="chat",
            acceptance_criteria=["List available fares"],
        ),
        budget=WorkflowBudget(
            steps=2, tokens=8, cost_microusd=6, tool_calls=0, wall_time_ms=120000
        ),
        max_tokens_per_call=4,
        max_cost_microusd_per_call=3,
    )
    async with await WorkflowEnvironment.start_local(
        data_converter=pydantic_data_converter
    ) as env:

        def worker() -> Worker:
            return Worker(
                env.client,
                task_queue=queue,
                workflows=[PlanningWorkflow],
                activities=[planner.decide],
            )

        async with worker():
            handle = await env.client.start_workflow(
                PlanningWorkflow.run, inputs, id=str(uuid4()), task_queue=queue
            )
            async with asyncio.timeout(60):
                while not (
                    question := await handle.query(PlanningWorkflow.pending_question)
                ):
                    await asyncio.sleep(0.1)
            assert planner.calls == 1 and question.number == 1
        # Temporal retains these signals even while no workflow worker is polling.
        await handle.signal(PlanningWorkflow.clarify, args=[99, "stale"])
        await handle.signal(PlanningWorkflow.clarify, args=[1, "Friday"])
        await handle.signal(PlanningWorkflow.clarify, args=[1, "duplicate"])
        async with worker():
            result = await handle.result()
            assert result.plan.steps[0].task == inputs.task
            assert result.reserved.steps == 2 and result.reserved.tokens == 8
            assert result.reserved.cost_microusd == 6 and planner.calls == 2
            blocked = inputs.model_copy(
                update={"budget": inputs.budget.model_copy(update={"tokens": 3})}
            )
            try:
                await env.client.execute_workflow(
                    PlanningWorkflow.run, blocked, id=str(uuid4()), task_queue=queue
                )
            except WorkflowFailureError as exc:
                assert (
                    isinstance(exc.cause, ApplicationError)
                    and exc.cause.type == "BudgetExceeded"
                )
            else:
                raise AssertionError("Over-budget plan executed")
            assert planner.calls == 2
    print(
        "PASS planning resumed after worker replacement and rejected over-budget dispatch"
    )


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(), timeout=240))
