import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from anthropic import AsyncAnthropic
from httpx2 import AsyncClient, MockTransport, Request, Response
from orbit_api.planner_context import assemble
from orbit_api.planner_worker import Planner
from orbit_gateway.memory import MemoryHit
from orbit_schemas import TaskSpec
from orbit_workflows.planning import Exchange, PlannerRequest
from temporalio.exceptions import ApplicationError


def request() -> PlannerRequest:
    return PlannerRequest(
        task=TaskSpec(
            goal="Compare deadlines",
            origin="chat",
            acceptance_criteria=["Cite the source"],
        ),
        specialists=["research", "writer"],
        exchanges=[],
        max_tokens=10000,
        max_cost_microusd=20000,
    )


def test_context_admits_whole_sourced_records_and_keeps_latest_answer() -> None:
    req = request()
    now = datetime.now(UTC)
    hit = MemoryHit(
        id=uuid4(),
        namespace="research",
        body="Deadline in May",
        source="event:1",
        confidence=0.8,
        created_at=now,
        last_used_at=now,
        expires_at=now,
    )
    req.exchanges = [
        Exchange(question="Old?", answer="量" * 4096),
        Exchange(question="Where?", answer="NZ"),
    ]
    context = assemble(
        req,
        [
            hit.model_copy(update={"body": "x" * 4096}),
            hit.model_copy(update={"source": "vault://identity/private"}),
            hit,
        ],
        ["compare programmes"],
    )
    user = json.loads(context.user)
    assert user["observations_newest_first"] == [{"question": "Where?", "answer": "NZ"}]
    assert user["memory"] == [
        {"body": hit.body, "source": hit.source, "confidence": 0.8}
    ]
    assert "vault" not in context.user and str(hit.id) not in context.user
    assert (
        assemble(request(), [], []).system == context.system
        and context.output_limit == 1000
    )
    req.exchanges.append(
        Exchange(question="Document?", answer="vault://documents/passport")
    )
    with pytest.raises(ValueError, match="clarification"):
        assemble(req, [], [])


def test_model_activity_uses_only_bounded_context_and_accepts_only_planning_decisions() -> (
    None
):
    calls: list[str] = []
    reported_tokens = 500
    reply = '{"kind":"ask_user","question":"Which year?"}'

    def handle(incoming: Request) -> Response:
        payload = json.loads(incoming.content)
        calls.append(incoming.url.path)
        assert incoming.url.host == "planner.invalid"
        assert "infisical:" not in str(payload).lower()
        if incoming.url.path.endswith("/count_tokens"):
            return Response(200, json={"input_tokens": reported_tokens})
        assert payload["max_tokens"] == 1000
        return Response(
            200,
            json={
                "id": "msg_fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [
                    {
                        "type": "text",
                        "text": reply,
                    }
                ],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 500, "output_tokens": 20},
            },
        )

    async def verify() -> None:
        nonlocal reported_tokens, reply
        async with AsyncAnthropic(
            api_key="fixture-only",
            base_url="https://planner.invalid",
            http_client=AsyncClient(transport=MockTransport(handle), trust_env=False),
        ) as provider:
            planner = Planner(
                provider, "fixture", 2, skills=["infisical://models/private"]
            )
            req = request()
            for invalid in [
                req.model_copy(update={"max_cost_microusd": 1}),
                req.model_copy(
                    update={
                        "task": req.task.model_copy(
                            update={"goal": "vault://private/record"}
                        )
                    }
                ),
            ]:
                with pytest.raises(ApplicationError):
                    await planner.decide(invalid)
            assert not calls
            assert json.loads(await planner.decide(req))["kind"] == "ask_user"
            reported_tokens = 9999
            with pytest.raises(ApplicationError, match="allowance"):
                await planner.decide(req)
            assert calls == [
                "/v1/messages/count_tokens",
                "/v1/messages",
                "/v1/messages/count_tokens",
            ]
            reported_tokens = 500
            reply = '{"kind":"call_tool","tool":"unexpected","arguments":{}}'
            with pytest.raises(ApplicationError, match="Invalid planning decision"):
                await planner.decide(req)

    asyncio.run(verify())
