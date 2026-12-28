"""Run the read-only cited source collector on a dedicated Temporal queue."""

import argparse
import asyncio
import json
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from httpx2 import AsyncBaseTransport
from mcp import Client as MCPClient
from mcp import types
from orbit_gateway.research import source_gateway
from orbit_workflows.research import Assignment, Finding, ResearchResult
from pydantic import BaseModel, HttpUrl, TypeAdapter
from temporalio import activity
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker


class PageEvidence(BaseModel):
    source: HttpUrl
    excerpt: str | None


class SourceCollector:
    def __init__(
        self,
        sources: Mapping[str, str],
        *,
        manifest: Path | None = None,
        transport: AsyncBaseTransport | None = None,
    ) -> None:
        self.sources = tuple(sources)
        self.gateway = source_gateway(sources, manifest=manifest, transport=transport)

    @activity.defn(name="orbit.research.collect.v1")
    async def collect(self, assignment: Assignment) -> ResearchResult:
        if (
            len(self.sources) > assignment.budget.tool_calls
            or assignment.budget.steps < 1
        ):
            raise ApplicationError(
                "Insufficient source collection budget",
                type="BudgetExceeded",
                non_retryable=True,
            )

        async def heartbeat() -> None:
            while True:
                activity.heartbeat()
                await asyncio.sleep(min(2, assignment.budget.wall_time_ms / 3000))

        pulse = asyncio.create_task(heartbeat())
        findings: list[Finding] = []
        try:
            async with (
                asyncio.timeout(assignment.budget.wall_time_ms / 1000),
                MCPClient(self.gateway.for_agent("research")) as client,
            ):
                for name in self.sources:
                    result = await client.call_tool(
                        "research.page_excerpt",
                        {"source": name, "query": assignment.task.goal},
                    )
                    if (
                        result.is_error
                        or not result.content
                        or not isinstance(result.content[0], types.TextContent)
                    ):
                        raise ApplicationError(
                            "Source read failed",
                            type="SourceUnavailable",
                            non_retryable=True,
                        )
                    evidence = PageEvidence.model_validate_json(result.content[0].text)
                    if evidence.excerpt:
                        findings.append(
                            Finding(
                                claim=f"{name} states: {evidence.excerpt}",
                                source=evidence.source,
                                excerpt=evidence.excerpt,
                            )
                        )
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
        if not findings:
            raise ApplicationError(
                "No matching source passage", type="NoEvidence", non_retryable=True
            )
        return ResearchResult(findings=findings)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sources",
        type=Path,
        required=True,
        help="JSON object mapping source labels to exact HTTPS URLs",
    )
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--address", default="localhost:7233")
    parser.add_argument("--queue", default="orbit-research-sources")
    args = parser.parse_args()
    sources = TypeAdapter(dict[str, str]).validate_python(
        json.loads(args.sources.read_text(encoding="utf-8")), strict=True
    )
    collector = SourceCollector(sources, manifest=args.manifest)
    temporal = await Client.connect(
        args.address, data_converter=pydantic_data_converter
    )
    await Worker(temporal, task_queue=args.queue, activities=[collector.collect]).run()


if __name__ == "__main__":
    asyncio.run(main())
