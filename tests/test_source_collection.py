import asyncio

import pytest
from httpx2 import MockTransport, Request, Response
from orbit_api.research_worker import SourceCollector
from orbit_kernel.budgets import WorkflowBudget
from orbit_schemas import TaskSpec
from orbit_workflows.research import Assignment
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment


def test_collection_reads_host_page_and_cites_visible_evidence() -> None:
    calls: list[str] = []
    url = "https://university.example/programmes/data"

    def upstream(request: Request) -> Response:
        calls.append(str(request.url))
        assert request.method == "GET" and "authorization" not in request.headers
        return Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<nav>deadline hidden</nav><main><p>Applications close on 1 October.</p></main>",
        )

    async def check() -> None:
        collector = SourceCollector(
            {"University": url}, transport=MockTransport(upstream)
        )
        inputs = Assignment(
            task=TaskSpec(
                goal="When do applications close?",
                origin="chat",
                acceptance_criteria=["Cite the deadline"],
            ),
            budget=WorkflowBudget(
                steps=1, tokens=0, cost_microusd=0, tool_calls=1, wall_time_ms=20000
            ),
        )
        env = ActivityEnvironment()
        with pytest.raises(ApplicationError, match="budget"):
            await env.run(
                collector.collect,
                inputs.model_copy(
                    update={
                        "budget": inputs.budget.model_copy(update={"tool_calls": 0})
                    }
                ),
            )
        assert not calls
        result = await env.run(collector.collect, inputs)
        assert str(result.findings[0].source) == url
        assert result.findings[0].excerpt == "Applications close on 1 October."
        assert calls == [url]
        with pytest.raises(ApplicationError, match="No matching source passage"):
            await env.run(
                collector.collect,
                inputs.model_copy(
                    update={
                        "task": inputs.task.model_copy(update={"goal": "unrelated"})
                    }
                ),
            )

    asyncio.run(check())
