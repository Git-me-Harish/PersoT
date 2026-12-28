"""Verify the gateway's credentialed adapter through its stdio process boundary."""

import asyncio
import json
import os
import secrets
import sys
from importlib.resources import files
from pathlib import Path

import pytest
from httpx2 import AsyncClient, MockTransport, Request, Response
from mcp import Client, StdioServerParameters, types
from orbit_gateway.github import repository_tool, serve


async def fixture_gateway(call_log: Path) -> None:
    token = "fixture-only-" + secrets.token_urlsafe(20)
    os.environ["ORBIT_GITHUB_READ_TOKEN"] = token
    calls = 0

    def upstream(request: Request) -> Response:
        nonlocal calls
        with call_log.open("a", encoding="ascii") as log:
            log.write(f"{request.method} {request.url}\n")
        assert str(request.url) == "https://api.github.com/repos/test/project"
        assert (
            request.method == "GET"
            and request.headers["Authorization"] == f"Bearer {token}"
        )
        calls += 1
        if calls == 1:
            return Response(
                200,
                json={
                    "archived": False,
                    "open_issues_count": 2,
                    "stargazers_count": 3,
                    "description": token,
                },
            )
        if calls == 2:
            return Response(307, headers={"Location": "https://other.invalid/"})
        if calls == 3:
            return Response(403, text=token)
        del os.environ["ORBIT_GITHUB_READ_TOKEN"]
        return Response(200, json={"archived": token})

    async with AsyncClient(
        transport=MockTransport(upstream), trust_env=False
    ) as client:
        await serve("test/project", client, call_log.with_suffix(".yaml"))
    assert calls == 4


async def check_boundary(call_log: Path) -> None:
    manifest = call_log.with_suffix(".yaml")
    original = (
        files("orbit_gateway")
        .joinpath("agents", "repository-reader", "agent.yaml")
        .read_text(encoding="utf-8")
    )
    manifest.write_text(original, encoding="utf-8")
    params = StdioServerParameters(
        command=sys.executable, args=[str(Path(__file__).resolve()), str(call_log)]
    )
    async with Client(params) as client:
        tools = await client.list_tools()
        assert [tool.name for tool in tools.tools] == ["github.repository_counts"]
        assert tools.tools[0].input_schema["properties"] == {}
        assert "fixture-only-" not in tools.model_dump_json()
        revoked = original.replace("version: 1", "version: 2").replace(
            "[github.repository_counts]", "[]"
        )
        for candidate in (
            revoked,
            original,
            "invalid: [",
            original.replace("version: 1", "version: 3") + "tools: []\n",
        ):
            manifest.write_text(candidate, encoding="utf-8")
            refused = await client.call_tool("github.repository_counts", {})
            assert refused.structured_content == {"status": "denied"}
            assert not (await client.list_tools()).tools
        assert not call_log.exists()
        manifest.write_text(
            original.replace("version: 1", "version: 3"), encoding="utf-8"
        )
        refused = await client.call_tool(
            "github.repository_counts", {"repository": "other/repo"}
        )
        assert refused.is_error and refused.structured_content == {
            "status": "invalid_arguments"
        }
        result = await client.call_tool("github.repository_counts", {})
        assert not result.is_error and isinstance(result.content[0], types.TextContent)
        assert json.loads(result.content[0].text) == {
            "archived": False,
            "open_issues_count": 2,
            "stargazers_count": 3,
        }
        assert "fixture-only-" not in result.model_dump_json()
        for _ in range(4):
            result = await client.call_tool("github.repository_counts", {})
            assert result.is_error and result.structured_content == {
                "status": "upstream_failed"
            }
            assert "fixture-only-" not in result.model_dump_json()


def test_stdio_credential_boundary(tmp_path: Path) -> None:
    call_log = tmp_path / "requests"
    asyncio.run(asyncio.wait_for(check_boundary(call_log), timeout=120))
    assert (
        call_log.read_text().splitlines()
        == ["GET https://api.github.com/repos/test/project"] * 4
    )


@pytest.mark.parametrize(
    "repository",
    ["wrong", "test/..", "test/.", "test/repo?redirect=1", "https://host/repo"],
)
def test_reject_invalid_repository(repository: str) -> None:
    async def check() -> None:
        async with AsyncClient(trust_env=False) as client:
            with pytest.raises(ValueError, match="owner/name"):
                repository_tool(repository, client)

    asyncio.run(check())


if __name__ == "__main__":
    asyncio.run(fixture_gateway(Path(sys.argv[1])))
