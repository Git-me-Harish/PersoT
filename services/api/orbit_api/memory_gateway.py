"""Serve task-bound episodic recall over a host-established stdio session."""

import argparse
import asyncio
import os
import sys
from pathlib import Path
from uuid import UUID

from mcp.server import Server
from mcp.server.stdio import stdio_server
from orbit_gateway.memory import EpisodeStore
from orbit_gateway.semantic import SemanticStore
from orbit_gateway.server import Gateway

from .registry import SpecialistRegistry


def memory_endpoint(
    store: EpisodeStore, registry: SpecialistRegistry, task: UUID, agent: str
) -> Server[None]:
    route = registry.snapshot().get(agent)
    if route is None:
        raise ValueError("Unknown specialist")
    namespaces = frozenset(route.memory.read)
    tools = [
        store.search_tool(task, namespaces),
        SemanticStore(store.conninfo).search_tool(namespaces),
    ]
    return Gateway(
        tools,
        {agent: frozenset(tool.name for tool in tools) if namespaces else frozenset()},
    ).for_agent(agent)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=UUID, required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--specialist-directory", type=Path, required=True)
    args = parser.parse_args()
    server = memory_endpoint(
        EpisodeStore(os.environ["ORBIT_MEMORY_DB_DSN"]),
        SpecialistRegistry(args.specialist_directory),
        args.task,
        args.agent,
    )
    async with stdio_server() as (incoming, outgoing):
        await server.run(incoming, outgoing, server.create_initialization_options())


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
