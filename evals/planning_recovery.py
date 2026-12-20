"""Exercise durable planning with a real Temporal service and a credential-free adapter."""

import asyncio
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import Plan, PlanStep, TaskSpec
from orbit_schemas.decisions import AskUser, UpdatePlan
from orbit_workflows.planning import PlannerRequest, PlanningInput, PlanningWorkflow
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


class FixturePlanner:
    def __init__(self, call_log: Path) -> None:
        self.call_log = call_log

    @activity.defn(name="orbit.planner.decide.v1")
    async def decide(self, request: PlannerRequest) -> str:
        # An invocation recorded outside worker memory remains visible after a kill.
        with self.call_log.open("a", encoding="ascii") as log:
            log.write(f"{len(request.exchanges)}\n")
        if not request.exchanges:
            return AskUser(kind="ask_user", question="Which day?").model_dump_json()
        assert request.exchanges[0].answer == "Friday"
        plan = Plan(
            steps=[PlanStep(id="search", agent_type="travel", task=request.task)]
        )
        return UpdatePlan(kind="update_plan", plan=plan).model_dump_json()


async def run_worker(target: str, queue: str, call_log: Path) -> None:
    client = await Client.connect(target, data_converter=pydantic_data_converter)
    await Worker(
        client,
        task_queue=queue,
        workflows=[PlanningWorkflow],
        activities=[FixturePlanner(call_log).decide],
    ).run()


def worker_process(target: str, queue: str, call_log: Path) -> None:
    asyncio.run(run_worker(target, queue, call_log))


async def verify(call_log: Path) -> None:
    planner = FixturePlanner(call_log)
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

        child = multiprocessing.get_context("spawn").Process(
            target=worker_process,
            args=(env.client.service_client.config.target_host, queue, call_log),
        )
        child.start()
        try:
            handle = await env.client.start_workflow(
                PlanningWorkflow.run, inputs, id=str(uuid4()), task_queue=queue
            )
            async with asyncio.timeout(60):
                while not (
                    question := await handle.query(PlanningWorkflow.pending_question)
                ):
                    await asyncio.sleep(0.1)
            assert call_log.read_text().splitlines() == ["0"] and question.number == 1
            assert child.is_alive()
        finally:
            if child.is_alive():
                child.kill()
            await asyncio.to_thread(child.join, 15)
            assert child.exitcode is not None and child.exitcode != 0
            child.close()
        # Temporal retains these signals even while no workflow worker is polling.
        await handle.signal(PlanningWorkflow.clarify, args=[99, "stale"])
        await handle.signal(PlanningWorkflow.clarify, args=[1, "Friday"])
        await handle.signal(PlanningWorkflow.clarify, args=[1, "duplicate"])
        async with worker():
            result = await handle.result()
            assert result.plan.steps[0].task == inputs.task
            assert result.reserved.steps == 2 and result.reserved.tokens == 8
            assert result.reserved.cost_microusd == 6
            assert call_log.read_text().splitlines() == ["0", "1"]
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
            assert call_log.read_text().splitlines() == ["0", "1"]
    print(
        "PASS same planning run resumed after forced worker kill; no repeated planner call"
    )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(
            asyncio.wait_for(verify(Path(directory) / "calls.log"), timeout=240)
        )
