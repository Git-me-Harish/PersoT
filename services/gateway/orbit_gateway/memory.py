"""Task-scoped episodic memory for trusted reflect writers and read-only MCP callers."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .server import RiskTier, ToolArguments, ToolBinding

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Embedding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    space: Text
    values: Annotated[list[float], Field(min_length=1, max_length=16000)]

    @field_validator("values")
    @classmethod
    def nonzero(cls, values: list[float]) -> list[float]:
        if not any(values):
            raise ValueError("Cosine retrieval requires a nonzero vector")
        return values


class Episode(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: UUID
    namespace: Text
    body: Text
    source: Text
    confidence: Annotated[float, Field(ge=0, le=1)]
    ttl_seconds: Annotated[int, Field(gt=0, le=180 * 86400)] = 180 * 86400
    embedding: Embedding | None = None


class MemoryQuery(ToolArguments):
    text: Text
    limit: Annotated[int, Field(ge=1, le=20)] = 5


class MemoryHit(BaseModel):
    id: UUID
    namespace: str
    body: str
    source: str
    confidence: float
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class EpisodeStore:
    conninfo: str = field(repr=False)

    async def record(self, task: UUID, episode: Episode) -> bool:
        """A stable event ID can publish once, including across deletion and expiry."""
        async with await AsyncConnection.connect(self.conninfo) as db:
            inserted = await db.execute(
                "INSERT INTO orbit_episode_identity VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                (task, episode.id),
            )
            if await inserted.fetchone() is None:
                return False
            vector = episode.embedding
            await db.execute(
                """INSERT INTO orbit_episode (task_id,id,namespace,body,source,confidence,expires_at,space,embedding)
                   VALUES (%s,%s,%s,%s,%s,%s,now()+make_interval(secs => %s),%s,%s::vector)""",
                (
                    task,
                    episode.id,
                    episode.namespace,
                    episode.body,
                    episode.source,
                    episode.confidence,
                    episode.ttl_seconds,
                    vector.space if vector else None,
                    json.dumps(vector.values) if vector else None,
                ),
            )
            return True

    async def forget(self, task: UUID, episode_id: UUID) -> None:
        async with await AsyncConnection.connect(self.conninfo) as db:
            await db.execute(
                "INSERT INTO orbit_episode_identity VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (task, episode_id),
            )
            await db.execute(
                "DELETE FROM orbit_episode WHERE task_id=%s AND id=%s",
                (task, episode_id),
            )

    async def purge_expired(self) -> int:
        async with await AsyncConnection.connect(self.conninfo) as db:
            return (
                await db.execute("DELETE FROM orbit_episode WHERE expires_at <= now()")
            ).rowcount

    async def search(
        self,
        task: UUID,
        namespaces: frozenset[str],
        query: MemoryQuery,
        embedding: Embedding | None = None,
    ) -> list[MemoryHit]:
        if not namespaces:
            return []
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as db:
            cursor = await db.execute(
                """WITH eligible AS MATERIALIZED (
                    SELECT * FROM orbit_episode WHERE task_id=%(task)s AND namespace=ANY(%(names)s) AND expires_at>now()
                ), lexical AS (
                    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(terms,q) DESC, id) AS rank
                    FROM eligible, plainto_tsquery('english',%(text)s) q WHERE terms @@ q
                ), semantic AS (
                    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector,id) AS rank
                    FROM eligible WHERE space=%(space)s AND vector_dims(embedding)=%(dims)s
                ), ranked AS (
                    SELECT id, sum(1.0/(60+rank)) AS score FROM (
                        SELECT * FROM lexical UNION ALL SELECT * FROM semantic
                    ) ranks GROUP BY id ORDER BY score DESC,id LIMIT %(limit)s
                ), used AS (
                    UPDATE orbit_episode e SET last_used_at=now() FROM ranked r
                    WHERE e.task_id=%(task)s AND e.id=r.id
                    RETURNING e.id,e.namespace,e.body,e.source,e.confidence,e.created_at,e.last_used_at,e.expires_at
                ) SELECT used.* FROM used JOIN ranked USING(id) ORDER BY ranked.score DESC,id""",
                {
                    "task": task,
                    "names": list(namespaces),
                    "text": query.text,
                    "limit": query.limit,
                    "space": embedding.space if embedding else None,
                    "vector": json.dumps(embedding.values) if embedding else None,
                    "dims": len(embedding.values) if embedding else None,
                },
            )
            return [MemoryHit.model_validate(row) for row in await cursor.fetchall()]

    def search_tool(self, task: UUID, namespaces: frozenset[str]) -> ToolBinding:
        async def read(args: ToolArguments) -> str:
            assert isinstance(args, MemoryQuery)
            hits = await self.search(task, namespaces, args)
            return json.dumps([hit.model_dump(mode="json") for hit in hits])

        return ToolBinding("memory.search_episodes", MemoryQuery, read, RiskTier.READ)
