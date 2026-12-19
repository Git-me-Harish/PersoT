"""Check the SDKs selected for the first Orbit delivery slice."""
import argparse
import asyncio
from uuid import uuid4

from anthropic import AsyncAnthropic
from cedarpy import is_authorized
from mcp import Client
from mcp.server import MCPServer
from compatibility_workflow import CompatibilityWorkflow
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


def check_policy() -> None:
    policy = 'permit(principal, action == Action::"read", resource);'
    for action, expected in [("read", True), ("send", False)]:
        request = {
            "principal": 'Agent::"test"',
            "action": f'Action::"{action}"',
            "resource": 'Tool::"fixture"',
        }
        if is_authorized(request, policy, []).allowed != expected:
            raise RuntimeError(f"Unexpected Cedar decision for {action}")
    print("PASS Cedar read allowed and send denied")


async def check_mcp() -> None:
    async with Client(MCPServer("orbit-compatibility")) as client:
        discovery = await client.session.discover()
        if "2026-07-28" not in discovery.supported_versions:
            raise RuntimeError("Required MCP revision missing")
    print("PASS MCP in-process server/discover for 2026-07-28")


async def check_temporal() -> None:
    async with await WorkflowEnvironment.start_local() as env:
        async with Worker(env.client, task_queue="compatibility", workflows=[CompatibilityWorkflow]):
            result = await env.client.execute_workflow(
                CompatibilityWorkflow.run, "hello", id=str(uuid4()), task_queue="compatibility"
            )
            if result != "hello":
                raise RuntimeError("Unexpected Temporal workflow result")
    print("PASS Temporal local workflow round trip")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", help="Also verify model IDs using Anthropic metadata")
    args = parser.parse_args()
    check_policy()
    await check_mcp()
    await asyncio.wait_for(check_temporal(), timeout=180)
    if args.models:
        async with AsyncAnthropic() as client:
            for model in args.models:
                result = await client.models.retrieve(model)
                print(f"PASS model lookup {model} -> {result.id}")


if __name__ == "__main__":
    asyncio.run(main())
