"""Verify scoped recall, provenance, TTL and deletion against real pgvector."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import Client, types
from orbit_api.memory_gateway import memory_endpoint
from orbit_api.registry import SpecialistRegistry
from orbit_gateway.memory import Embedding, Episode, EpisodeStore, MemoryQuery
from psycopg import AsyncConnection


async def verify(root: Path) -> None:
    dsn = os.environ["ORBIT_TEST_DB_DSN"]
    store = EpisodeStore(dsn)
    task, other = uuid4(), uuid4()
    vector = Embedding(space="fixture", values=[1.0, 0.0])
    query = MemoryQuery(text="deadline")
    scopes = frozenset({"research"})

    def make(text: str, namespace: str = "research") -> Episode:
        return Episode(
            id=uuid4(),
            namespace=namespace,
            body=text,
            source="fixture:observation",
            confidence=0.9,
            embedding=vector,
        )

    lexical = make("The deadline moved")
    semantic = make("Applications close in May")
    hidden = make("Hidden deadline", "travel")
    expired = make("Expired deadline")
    alien = make("Different space").model_copy(
        update={"embedding": Embedding(space="other", values=[1.0, 0.0, 0.0])}
    )
    for item in [lexical, semantic, hidden, expired, alien]:
        assert await store.record(task, item)
    assert await store.record(other, lexical)
    async with await AsyncConnection.connect(dsn) as db:
        await db.execute(
            "UPDATE orbit_episode SET expires_at=now() WHERE task_id=%s AND id=%s",
            (task, expired.id),
        )
    assert not await store.search(task, frozenset(), query, vector)
    hits = await store.search(task, scopes, query, vector)
    assert [hit.id for hit in hits] == [lexical.id, semantic.id]
    assert all(
        hit.source == "fixture:observation"
        and hit.created_at <= hit.last_used_at < hit.expires_at
        for hit in hits
    )
    directory = root / "research"
    directory.mkdir()
    path = directory / "agent.yaml"
    base = "name: research\nversion: 1\nworkflow: orbit.research.child.v1\nkind: collector\nconcurrency: 1\n"
    path.write_text(base, encoding="utf-8")
    registry = SpecialistRegistry(root)
    async with Client(memory_endpoint(store, registry, task, "research")) as restricted:
        assert not (await restricted.list_tools()).tools
    path.write_text(
        base.replace("version: 1", "version: 2") + "memory: {read: [research]}\n",
        encoding="utf-8",
    )
    async with Client(memory_endpoint(store, registry, task, "research")) as client:
        tool = next(
            item
            for item in (await client.list_tools()).tools
            if item.name == "memory.search_episodes"
        )
        denied = await client.call_tool(
            tool.name, {"text": "deadline", "namespace": "travel"}
        )
        assert denied.is_error
        result = await client.call_tool(tool.name, {"text": "deadline"})
        assert not result.is_error and isinstance(result.content[0], types.TextContent)
        assert [hit["id"] for hit in json.loads(result.content[0].text)] == [
            str(lexical.id)
        ]
    await store.forget(task, lexical.id)
    assert not await store.record(task, lexical)
    assert await store.purge_expired() >= 1
    assert not await store.record(task, expired)
    assert [hit.id for hit in await store.search(task, scopes, query, vector)] == [
        semantic.id
    ]
    assert [hit.id for hit in await store.search(other, scopes, query)] == [lexical.id]
    async with await AsyncConnection.connect(dsn) as db:
        row = await (
            await db.execute(
                "SELECT count(*) FROM orbit_episode WHERE task_id=%s AND id=ANY(%s)",
                (task, [lexical.id, expired.id]),
            )
        ).fetchone()
        assert row == (0,)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(asyncio.wait_for(verify(Path(directory)), 60))
