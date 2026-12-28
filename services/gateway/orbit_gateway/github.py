"""Read-only GitHub repository metadata for a host-selected repository."""

import argparse
import asyncio
import os
import re
from importlib.resources import files
from pathlib import Path

from httpx2 import AsyncClient
from mcp.server.stdio import stdio_server
from pydantic import BaseModel, ConfigDict, NonNegativeInt

from .manifest import RepositoryGrants
from .server import Gateway, RiskTier, ToolArguments, ToolBinding


class RepositoryCounts(BaseModel):
    model_config = ConfigDict(strict=True)

    archived: bool
    open_issues_count: NonNegativeInt
    stargazers_count: NonNegativeInt


def repository_tool(repository: str, client: AsyncClient) -> ToolBinding:
    if not re.fullmatch(
        r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository
    ) or repository.split("/")[1] in {".", ".."}:
        raise ValueError("Expected a GitHub repository in owner/name form")
    url = f"https://api.github.com/repos/{repository}"

    async def read(args: ToolArguments) -> str:
        token = os.environ.get("ORBIT_GITHUB_READ_TOKEN")
        if not token:
            raise RuntimeError("Missing GitHub repository credential")
        response = await client.get(
            url,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
        )
        response.raise_for_status()
        return RepositoryCounts.model_validate_json(response.content).model_dump_json()

    return ToolBinding("github.repository_counts", ToolArguments, read, RiskTier.READ)


async def serve(
    repository: str, client: AsyncClient, manifest: Path | None = None
) -> None:
    tool = repository_tool(repository, client)
    grants = RepositoryGrants(
        manifest
        or files(__package__).joinpath("agents", "repository-reader", "agent.yaml")
    )
    server = Gateway(
        [tool],
        {"repository-reader": frozenset({tool.name})},
        manifest_permits=grants.permits,
    ).for_agent("repository-reader")
    async with stdio_server() as (incoming, outgoing):
        await server.run(incoming, outgoing, server.create_initialization_options())


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument(
        "--manifest", type=Path, help="Host-managed repository-reader YAML manifest"
    )
    args = parser.parse_args()
    async with AsyncClient(trust_env=False, timeout=10) as client:
        await serve(args.repository, client, args.manifest)


if __name__ == "__main__":
    asyncio.run(main())
