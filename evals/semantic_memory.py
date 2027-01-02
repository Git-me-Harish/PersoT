"""Exercise operator confirmation, racing corrections and deletion on PostgreSQL."""

import asyncio
import json
import os
from uuid import uuid4

from mcp import Client, types
from orbit_gateway.semantic import Fact, Proposal, SemanticStore
from orbit_gateway.server import Gateway
from psycopg import AsyncConnection


async def verify() -> None:
    dsn = os.environ["ORBIT_TEST_DB_DSN"]
    store = SemanticStore(dsn)
    fact_id = uuid4()
    namespace = f"research-{fact_id}"
    content = Fact(
        namespace=namespace,
        subject="Operator",
        relation="prefers",
        value="early departures",
        source="operator:fixture",
        confidence=1,
    )
    initial = Proposal(id=uuid4(), fact_id=fact_id, base_revision=0, content=content)
    await asyncio.gather(store.propose(initial), store.propose(initial))
    tool = store.search_tool(frozenset({namespace}))
    server = Gateway([tool], {"research": frozenset({tool.name})}).for_agent("research")
    async with Client(server) as client:

        async def recall() -> list[dict[str, object]]:
            result = await client.call_tool(tool.name, {"text": "departures"})
            assert not result.is_error and isinstance(
                result.content[0], types.TextContent
            )
            rows: list[dict[str, object]] = json.loads(result.content[0].text)
            return rows

        assert not await recall()
        assert any(row["id"] == initial.id for row in await store.pending())
        assert (await store.review(initial.id))["before"] is None
        await store.settle(initial.id, "confirmed")
        assert (await recall())[0]["revision"] == 1
        changes = [
            Proposal(
                id=uuid4(),
                fact_id=fact_id,
                base_revision=1,
                content=content.model_copy(update={"value": value}),
            )
            for value in ("late departures", "midday departures")
        ]
        for proposal in changes:
            await store.propose(proposal)
            assert (await store.review(proposal.id))["before"] == content.model_dump()
        outcomes = await asyncio.gather(
            *(store.settle(p.id, "confirmed") for p in changes), return_exceptions=True
        )
        assert (
            outcomes.count(None) == 1
            and sum(isinstance(v, ValueError) for v in outcomes) == 1
        )
        winner = changes[outcomes.index(None)]
        loser = next(p for p in changes if p != winner)
        await store.settle(winner.id, "confirmed")
        await store.settle(loser.id, "rejected")
        history = [row for row in await store.export() if row["fact_id"] == fact_id]
        assert sorted(row["state"] for row in history) == [
            "confirmed",
            "confirmed",
            "rejected",
        ]
        (current,) = await recall()
        assert (
            current["revision"] == 2
            and current["content"] == winner.content.model_dump()
        )
        other = store.search_tool(frozenset({"other"}))
        async with Client(
            Gateway([other], {"other": frozenset({other.name})}).for_agent("other")
        ) as isolated:
            denied = await isolated.call_tool(other.name, {"text": "departures"})
            assert (
                isinstance(denied.content[0], types.TextContent)
                and json.loads(denied.content[0].text) == []
            )
        await store.forget(fact_id)
        assert all(row["fact_id"] != fact_id for row in await store.export())
        assert not await recall()
        try:
            await store.propose(initial)
        except ValueError:
            pass
        else:
            raise AssertionError("Deleted fact was restored")
        async with await AsyncConnection.connect(dsn) as db:
            assert await (
                await db.execute(
                    "SELECT count(*) FROM orbit_fact_proposal WHERE fact_id=%s",
                    (fact_id,),
                )
            ).fetchone() == (0,)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(), 60))
