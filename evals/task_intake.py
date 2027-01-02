"""Check HTTP task intake, replay and readback against a real Temporal server."""

import asyncio
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from httpx2 import ASGITransport, AsyncClient
from orbit_api.app import create_app
from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import Plan, PlanStep
from orbit_schemas.decisions import UpdatePlan
from orbit_workflows.planning import PlannerRequest, PlanningWorkflow
from orbit_workflows.research import (
    Assignment,
    Finding,
    ResearchChild,
    ResearchResult,
    ResearchSupervisor,
    ResearchWriter,
)
from pydantic import HttpUrl
from temporalio import activity
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


async def verify(route_root: Path) -> None:
    invocations = 0

    @activity.defn(name="orbit.planner.decide.v1")
    async def decide(request: PlannerRequest) -> str:
        nonlocal invocations
        invocations += 1
        if request.specialists is None:
            assert request.max_tokens == 0 and request.max_cost_microusd == 0
        else:
            assert request.max_tokens == 10000 and request.max_cost_microusd == 20000
        plan = Plan(
            steps=[PlanStep(id="search", agent_type="research", task=request.task)]
        )
        if request.task.goal == "Pinned route":
            plan = Plan(
                steps=[PlanStep(id="search", agent_type="catalogue", task=request.task)]
            )
        if request.task.goal in ("Compare sources", "Unsupported specialist"):
            plan.steps.insert(
                0,
                PlanStep(
                    id="summary",
                    agent_type="research"
                    if request.task.goal == "Compare sources"
                    else "unknown",
                    task=request.task.model_copy(
                        update={"goal": "Summarize the cited evidence"}
                    ),
                    depends_on=["search"],
                ),
            )
        if request.task.goal == "Over budget":
            plan = Plan(
                steps=[
                    PlanStep(id=str(i), agent_type="research", task=request.task)
                    for i in range(5)
                ]
            )
        if request.task.goal in ("Compare programmes", "Missing evidence"):
            schools = ["north", "south", "west"]
            plan = Plan(
                steps=[
                    PlanStep(
                        id="report",
                        agent_type="writer",
                        task=request.task,
                        depends_on=schools
                        if request.task.goal == "Compare programmes"
                        else [],
                    ),
                    *[
                        PlanStep(
                            id=name,
                            agent_type="research",
                            task=request.task.model_copy(update={"goal": name}),
                        )
                        for name in schools
                    ],
                ]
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

        collected: list[str] = []

        @activity.defn(name="orbit.research.collect.v1")
        async def collect(assignment: Assignment) -> ResearchResult:
            collected.append(assignment.task.goal)
            if assignment.task.goal == "Summarize the cited evidence":
                assert list(assignment.prior_results) == ["search"]
                return assignment.prior_results["search"]
            assert not assignment.prior_results
            if assignment.task.goal in ("north", "south", "west"):
                name = assignment.task.goal
                finding = Finding(
                    claim="Unverified paraphrase",
                    source=HttpUrl(f"https://example.org/{name}"),
                    excerpt=f"{name} application deadline is 1 May.",
                )
                return ResearchResult(findings=[finding, finding])
            return ResearchResult(
                findings=[
                    Finding(
                        claim="Fixture finding",
                        source=HttpUrl("https://example.org/source"),
                        excerpt="Fixture evidence",
                    )
                ]
            )

        allocation = WorkflowBudget(
            steps=1, tokens=0, cost_microusd=0, tool_calls=1, wall_time_ms=30000
        )
        total = allocation.model_copy(
            update={"steps": 5, "tool_calls": 3, "wall_time_ms": 120000}
        )
        for name in ("research", "writer", "catalogue"):
            original = "research" if name == "catalogue" else name
            manifest = (
                files("orbit_api")
                .joinpath("agents", original, "agent.yaml")
                .read_text(encoding="utf-8")
            )
            (route_root / name).mkdir()
            manifest = manifest.replace("concurrency: 3", "concurrency: 1")
            (route_root / name / "agent.yaml").write_text(
                manifest.replace(f"name: {original}", f"name: {name}"), encoding="utf-8"
            )
        routed = create_app(
            env.client,
            specialist_directory=route_root,
            queue=queue,
            task_budget=total.model_copy(
                update={"tokens": 10000, "cost_microusd": 20000}
            ),
            planner_queue=f"{queue}-model",
            planner_tokens_per_call=10000,
            planner_cost_microusd_per_call=20000,
            research_allocation=allocation,
            collection_queue=f"{queue}-sources",
        )
        async with AsyncClient(
            transport=ASGITransport(app=routed), base_url="http://localhost"
        ) as api:
            pinned = {**body, "text": "Pinned route"}
            accepted = await api.post(
                "/v1/tasks", headers={"Idempotency-Key": str(uuid4())}, json=pinned
            )
            assert accepted.status_code == 202
            (route_root / "catalogue" / "agent.yaml").unlink()
            (route_root / "catalogue").rmdir()
            removed = await api.post(
                "/v1/tasks", headers={"Idempotency-Key": str(uuid4())}, json=pinned
            )
            assert removed.status_code == 202
        async with (
            Worker(
                env.client,
                task_queue=queue,
                workflows=[
                    PlanningWorkflow,
                    ResearchSupervisor,
                    ResearchChild,
                    ResearchWriter,
                ],
            ),
            Worker(env.client, task_queue=f"{queue}-model", activities=[decide]),
            Worker(env.client, task_queue=f"{queue}-sources", activities=[collect]),
            AsyncClient(
                transport=ASGITransport(app=routed), base_url="http://localhost"
            ) as http,
        ):
            for receipt, expected in ((accepted, "researched"), (removed, "failed")):
                async with asyncio.timeout(60):
                    while (
                        state := (await http.get(receipt.headers["Location"])).json()[
                            "status"
                        ]
                    ) == "planning":
                        await asyncio.sleep(0.1)
                assert state == expected
            assert collected == ["Pinned route"]
            for goal, expected in (
                ("Unsupported specialist", "failed"),
                ("Over budget", "failed"),
                ("Missing evidence", "failed"),
                ("Compare sources", "researched"),
                ("Compare programmes", "researched"),
            ):
                collected.clear()
                response = await http.post(
                    "/v1/tasks",
                    headers={"Idempotency-Key": str(uuid4())},
                    json={**body, "text": goal},
                )
                assert response.status_code == 202
                async with asyncio.timeout(60):
                    while (
                        final := (await http.get(response.headers["Location"])).json()
                    )["status"] == "planning":
                        await asyncio.sleep(0.1)
                assert final["status"] == expected
                if expected == "failed":
                    assert not collected
                elif goal == "Compare programmes":
                    batch_handle = env.client.get_workflow_handle(
                        f"{final['run_id']}/research"
                    )
                    active_children = 0
                    completed_children = 0
                    async for event in batch_handle.fetch_history_events():
                        if event.HasField(
                            "start_child_workflow_execution_initiated_event_attributes"
                        ):
                            active_children += 1
                            assert active_children == 1
                        if event.HasField(
                            "child_workflow_execution_completed_event_attributes"
                        ):
                            active_children -= 1
                            completed_children += 1
                    assert active_children == 0 and completed_children == 4
                    assert sorted(collected) == ["north", "south", "west"]
                    report = final["planning_result"]["research"]
                    written = report["sections"][0]
                    document = written["document"]
                    assert document["title"] == goal and len(written["findings"]) == 3
                    assert report["reserved"]["steps"] == 4
                    assert report["reserved"]["tool_calls"] == 3
                    assert len(document["sources"]) == len(document["evidence"]) == 3
                    for section in document["evidence"]:
                        name = section["step_id"]
                        assert section["goal"] == name and len(section["passages"]) == 1
                        passage = section["passages"][0]
                        assert (
                            passage["excerpt"]
                            == f"{name} application deadline is 1 May."
                        )
                        assert (
                            document["sources"][passage["source_number"] - 1]
                            == f"https://example.org/{name}"
                        )
                    assert all(
                        item["claim"] == item["excerpt"] for item in written["findings"]
                    )
                else:
                    assert collected == [
                        "Compare sources",
                        "Summarize the cited evidence",
                    ]
                    report = final["planning_result"]["research"]
                    assert report["reserved"]["steps"] == 2
                    assert len(report["sections"]) == 2
                    assert (
                        report["sections"][0]["findings"][0]["source"]
                        == "https://example.org/source"
                    )
    print(
        "PASS HTTP task submission, concurrent retry, conflict, plan readback and closed-run replay"
    )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(asyncio.wait_for(verify(Path(directory)), timeout=180))
