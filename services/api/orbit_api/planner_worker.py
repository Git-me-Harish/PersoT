"""Trusted, budgeted planning activity with task-scoped episodic recall."""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from uuid import UUID

from anthropic import APIError, AsyncAnthropic
from orbit_gateway.memory import EpisodeStore, MemoryQuery
from orbit_schemas.decisions import AskUser, UpdatePlan
from orbit_workflows.planning import PlannerRequest
from pydantic import TypeAdapter, ValidationError
from temporalio import activity
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from .planner_context import assemble


class Planner:
    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        max_microusd_per_token: int,
        *,
        memory: EpisodeStore | None = None,
        namespaces: frozenset[str] = frozenset(),
        skills: Sequence[str] = (),
    ) -> None:
        if max_microusd_per_token <= 0 or not model.strip():
            raise ValueError("Model ID and positive upper-bound token rate required")
        self.client = client
        self.model = model
        self.rate = max_microusd_per_token
        self.memory = memory
        self.namespaces = namespaces
        self.skills = tuple(skills)

    @activity.defn(name="orbit.planner.decide.v1")
    async def decide(self, request: PlannerRequest) -> str:
        if (
            request.max_tokens <= 0
            or request.max_cost_microusd < request.max_tokens * self.rate
        ):
            raise ApplicationError(
                "Insufficient planning allowance",
                type="BudgetExceeded",
                non_retryable=True,
            )
        hits = []
        if self.memory is not None and self.namespaces:
            task_id = UUID(str(activity.info().workflow_id))
            hits = await self.memory.search(
                task_id, self.namespaces, MemoryQuery(text=request.task.goal)
            )
        try:
            prompt = assemble(request, hits, self.skills)
        except ValueError:
            raise ApplicationError(
                "Required context cannot be admitted",
                type="InvalidContext",
                non_retryable=True,
            ) from None
        try:
            provider = self.client.with_options(max_retries=0)
            count = await provider.messages.count_tokens(
                model=self.model,
                system=prompt.system,
                messages=[{"role": "user", "content": prompt.user}],
            )
            if count.input_tokens + prompt.output_limit + 128 > request.max_tokens:
                raise ApplicationError(
                    "Insufficient planning allowance",
                    type="BudgetExceeded",
                    non_retryable=True,
                )
            response = await provider.messages.create(
                model=self.model,
                system=prompt.system,
                messages=[{"role": "user", "content": prompt.user}],
                max_tokens=prompt.output_limit,
            )
        except APIError:
            raise ApplicationError(
                "Planning provider unavailable",
                type="ProviderUnavailable",
                non_retryable=True,
            ) from None
        if (
            response.stop_reason != "end_turn"
            or len(response.content) != 1
            or response.content[0].type != "text"
        ):
            raise ApplicationError(
                "Incomplete planning decision",
                type="InvalidDecision",
                non_retryable=True,
            )
        try:
            decision = TypeAdapter(AskUser | UpdatePlan).validate_json(
                response.content[0].text
            )
        except ValidationError:
            raise ApplicationError(
                "Invalid planning decision", type="InvalidDecision", non_retryable=True
            ) from None
        return decision.model_dump_json()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--max-microusd-per-token", type=int, required=True)
    parser.add_argument("--read-namespace", action="append", default=[])
    parser.add_argument("--address", default="localhost:7233")
    parser.add_argument("--queue", default="orbit-planner-model")
    args = parser.parse_args()
    memory = (
        EpisodeStore(os.environ["ORBIT_MEMORY_DB_DSN"]) if args.read_namespace else None
    )
    temporal = await Client.connect(
        args.address, data_converter=pydantic_data_converter
    )
    async with AsyncAnthropic() as client:
        planner = Planner(
            client,
            args.model,
            args.max_microusd_per_token,
            memory=memory,
            namespaces=frozenset(args.read_namespace),
        )
        await Worker(temporal, task_queue=args.queue, activities=[planner.decide]).run()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
