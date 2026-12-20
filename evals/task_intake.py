"""Check HTTP task intake, replay and readback against a real Temporal server."""

import asyncio
from uuid import uuid4

from httpx2 import ASGITransport, AsyncClient
from orbit_api.app import create_app
from orbit_schemas import Plan, PlanStep
from orbit_schemas.decisions import UpdatePlan
from orbit_workflows.planning import PlannerRequest, PlanningWorkflow
from temporalio import activity
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


async def verify() -> None:
    invocations = 0

    @activity.defn(name="orbit.planner.decide.v1")
    async def decide(request: PlannerRequest) -> str:
        nonlocal invocations
        invocations += 1
        assert request.max_tokens == 0 and request.max_cost_microusd == 0
        plan = Plan(
            steps=[PlanStep(id="search", agent_type="research", task=request.task)]
        )
        return UpdatePlan(kind="update_plan", plan=plan).model_dump_json()

    queue = f"intake-{uuid4()}"
    body = {"text": "Find available seats", "acceptance_criteria": ["List seat IDs"]}
    headers = {"Idempotency-Key": str(uuid4())}
    async with await WorkflowEnvironment.start_local(
        data_converter=pydantic_data_converter
    ) as env:
        app = create_app(env.client, queue=queue)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as http:
            assert (await http.post("/v1/tasks", json=body)).status_code == 422
            assert (
                await http.post(
                    "/v1/tasks", headers=headers, json={"text": "Missing criteria"}
                )
            ).status_code == 422
            assert (await http.get(f"/v1/tasks/{uuid4()}")).status_code == 404
            first, retry = await asyncio.gather(
                *(http.post("/v1/tasks", headers=headers, json=body) for _ in range(2))
            )
            assert first.status_code == retry.status_code == 202
            assert first.json() == retry.json()
            path = first.headers["Location"]
            status = (await http.get(path)).json()
            assert status["status"] == "planning" and status["id"] == first.json()["id"]
            conflict = await http.post(
                "/v1/tasks", headers=headers, json={**body, "text": "Different request"}
            )
            assert conflict.status_code == 409
            async with Worker(
                env.client,
                task_queue=queue,
                workflows=[PlanningWorkflow],
                activities=[decide],
            ):
                async with asyncio.timeout(60):
                    while (final := (await http.get(path)).json())[
                        "status"
                    ] == "planning":
                        await asyncio.sleep(0.1)
            assert final["status"] == "planned" and final["run_id"] == status["run_id"]
            spec = final["planning_result"]["plan"]["steps"][0]["task"]
            assert spec == {
                "goal": body["text"],
                "origin": "chat",
                "acceptance_criteria": body["acceptance_criteria"],
            }
            replay = await http.post("/v1/tasks", headers=headers, json=spec)
            assert replay.status_code == 202 and replay.json() == first.json()
            assert (await http.get(path)).json() == final and invocations == 1
    print(
        "PASS HTTP task submission, concurrent retry, conflict, plan readback and closed-run replay"
    )


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(), timeout=180))
