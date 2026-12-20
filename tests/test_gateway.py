import asyncio

import pytest
from mcp import Client, types
from orbit_gateway.server import Gateway, RiskTier, ToolArguments, ToolBinding


class Search(ToolArguments):
    query: str


def outcome(result: types.CallToolResult) -> str:
    assert len(result.content) == 1 and isinstance(result.content[0], types.TextContent)
    return result.content[0].text


async def exercise_gateway() -> None:
    calls: list[str] = []

    async def search(args: ToolArguments) -> str:
        assert isinstance(args, Search)
        calls.append(args.query)
        return "found"

    tools = [
        ToolBinding(f"fixture.tier{tier.value}", Search, search, tier)
        for tier in RiskTier
    ]
    tools.append(ToolBinding("fixture.unclassified", Search, search))
    tools.extend(
        [
            ToolBinding(
                "fixture.elevated",
                Search,
                search,
                RiskTier.READ,
                lambda _: RiskTier.HUMAN_ONLY,
            ),
            ToolBinding(
                "fixture.floor",
                Search,
                search,
                RiskTier.IRREVERSIBLE,
                lambda _: RiskTier.READ,
            ),
        ]
    )
    gateway = Gateway(
        tools,
        {
            "research": frozenset({"fixture.tier0"}),
            "operator": frozenset(t.name for t in tools),
        },
    )
    arguments = {"query": "Friday"}
    async with Client(gateway.for_agent("research")) as client:
        assert [item.name for item in (await client.list_tools()).tools] == [
            "fixture.tier0"
        ]
        allowed = await client.call_tool("fixture.tier0", arguments)
        assert not allowed.is_error and outcome(allowed) == "found"
        for name in ("fixture.tier2", "missing"):
            denied = await client.call_tool(name, arguments)
            assert denied.is_error and outcome(denied) == "denied"
        for injected in (
            {"approved": True},
            {"agent": "operator"},
            {"tier": 0},
            {"query": 5},
        ):
            invalid = await client.call_tool("fixture.tier0", {**arguments, **injected})
            assert invalid.is_error and outcome(invalid) == "invalid_arguments"

    async with Client(gateway.for_agent("operator")) as client:
        for name, expected in [
            ("fixture.tier1", "idempotency_required"),
            ("fixture.tier2", "approval_required"),
            ("fixture.tier3", "approval_required"),
            ("fixture.tier4", "human_handoff"),
            ("fixture.unclassified", "approval_required"),
            ("fixture.elevated", "human_handoff"),
            ("fixture.floor", "approval_required"),
        ]:
            result = await client.call_tool(name, arguments)
            assert result.is_error and outcome(result) == expected
            assert result.structured_content == {"status": expected}

    async with Client(gateway.for_agent("unknown")) as client:
        assert (await client.list_tools()).tools == []
        assert outcome(await client.call_tool("fixture.tier0", arguments)) == "denied"
    assert calls == ["Friday"]
    with pytest.raises(ValueError, match="Duplicate"):
        Gateway([tools[0], tools[0]], {})


def test_gateway_grants_and_risk_tiers_over_mcp() -> None:
    asyncio.run(exercise_gateway())
