"""Versioned curator proposals. Only explicit operator confirmation publishes a fact."""

import json
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .memory import MemoryQuery, Text
from .server import RiskTier, ToolArguments, ToolBinding


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    namespace: Text
    subject: Text
    relation: Text
    value: Text
    source: Text
    confidence: Annotated[float, Field(ge=0, le=1)]

    @model_validator(mode="after")
    def ordinary_memory(self) -> Self:
        if any(
            marker in self.model_dump_json().casefold()
            for marker in ("vault:", "infisical:")
        ):
            raise ValueError("Private references cannot enter semantic memory")
        return self


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: UUID
    fact_id: UUID
    base_revision: Annotated[int, Field(ge=0)]
    content: Fact


@dataclass(frozen=True)
class SemanticStore:
    conninfo: str = field(repr=False)

    async def export(self) -> list[dict[str, Any]]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as db:
            return await (
                await db.execute("""SELECT p.id,p.fact_id,p.base_revision,h.revision AS current_revision,
                p.content,p.state,p.created_at,p.confirmed_at,p.last_used_at FROM orbit_fact_proposal p
                JOIN orbit_fact h ON h.id=p.fact_id WHERE NOT h.deleted ORDER BY p.fact_id,p.base_revision,p.created_at,p.id""")
            ).fetchall()

    async def pending(self) -> list[dict[str, Any]]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as db:
            return await (
                await db.execute(
                    "SELECT id,fact_id,base_revision,created_at FROM orbit_fact_proposal WHERE state='pending' ORDER BY created_at,id"
                )
            ).fetchall()

    async def propose(self, proposal: Proposal) -> None:
        async with await AsyncConnection.connect(self.conninfo) as db:
            await db.execute(
                "INSERT INTO orbit_fact(id) VALUES (%s) ON CONFLICT DO NOTHING",
                (proposal.fact_id,),
            )
            head = await (
                await db.execute(
                    "SELECT revision,deleted FROM orbit_fact WHERE id=%s FOR UPDATE",
                    (proposal.fact_id,),
                )
            ).fetchone()
            if head is None or head[1]:
                raise ValueError("Fact deleted")
            content = proposal.content.model_dump()
            prior = await (
                await db.execute(
                    "SELECT fact_id,base_revision,content FROM orbit_fact_proposal WHERE id=%s",
                    (proposal.id,),
                )
            ).fetchone()
            if prior == (proposal.fact_id, proposal.base_revision, content):
                return
            if prior or head[0] != proposal.base_revision:
                raise ValueError("Conflicting proposal or stale revision")
            await db.execute(
                "INSERT INTO orbit_fact_proposal(id,fact_id,base_revision,content) VALUES (%s,%s,%s,%s)",
                (proposal.id, proposal.fact_id, proposal.base_revision, Jsonb(content)),
            )

    async def review(self, proposal_id: UUID) -> dict[str, Any]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as db:
            row = await (
                await db.execute(
                    """SELECT p.id,p.fact_id,p.state,p.base_revision,h.revision AS current_revision,
                previous.content AS before,p.content AS proposed,p.created_at,p.confirmed_at
                FROM orbit_fact_proposal p JOIN orbit_fact h ON h.id=p.fact_id
                LEFT JOIN orbit_fact_proposal previous ON previous.fact_id=p.fact_id AND previous.state='confirmed'
                    AND previous.base_revision=p.base_revision-1 WHERE p.id=%s""",
                    (proposal_id,),
                )
            ).fetchone()
            if row is None:
                raise ValueError("Unknown proposal")
            return row

    async def settle(
        self, proposal_id: UUID, decision: Literal["confirmed", "rejected"]
    ) -> None:
        if decision not in ("confirmed", "rejected"):
            raise ValueError("Unknown decision")
        async with await AsyncConnection.connect(self.conninfo) as db:
            head = await (
                await db.execute(
                    """SELECT h.id,h.revision FROM orbit_fact h
                JOIN orbit_fact_proposal p ON h.id=p.fact_id WHERE p.id=%s AND NOT h.deleted FOR UPDATE OF h""",
                    (proposal_id,),
                )
            ).fetchone()
            if head is None:
                raise ValueError("Unknown proposal")
            proposal = await (
                await db.execute(
                    "SELECT state,base_revision FROM orbit_fact_proposal WHERE id=%s",
                    (proposal_id,),
                )
            ).fetchone()
            assert proposal is not None
            if proposal[0] == decision:
                return
            if proposal[0] != "pending" or (
                decision == "confirmed" and proposal[1] != head[1]
            ):
                raise ValueError("Proposal settled or stale")
            if decision == "confirmed":
                await db.execute(
                    "UPDATE orbit_fact SET revision=revision+1 WHERE id=%s", (head[0],)
                )
            await db.execute(
                """UPDATE orbit_fact_proposal SET state=%s,confirmed_at=CASE WHEN %s::text='confirmed' THEN now() END WHERE id=%s""",
                (decision, decision, proposal_id),
            )

    async def forget(self, fact_id: UUID) -> None:
        async with await AsyncConnection.connect(self.conninfo) as db:
            await db.execute(
                "INSERT INTO orbit_fact(id,deleted) VALUES (%s,true) ON CONFLICT(id) DO UPDATE SET deleted=true",
                (fact_id,),
            )
            await db.execute(
                "DELETE FROM orbit_fact_proposal WHERE fact_id=%s", (fact_id,)
            )

    def search_tool(self, namespaces: frozenset[str]) -> ToolBinding:
        async def read(args: ToolArguments) -> str:
            assert isinstance(args, MemoryQuery)
            async with await AsyncConnection.connect(
                self.conninfo, row_factory=dict_row
            ) as db:
                rows = await (
                    await db.execute(
                        """WITH matches AS (
                    SELECT p.id,h.id AS fact_id,h.revision FROM orbit_fact h JOIN orbit_fact_proposal p
                    ON h.id=p.fact_id AND p.base_revision=h.revision-1 AND p.state='confirmed'
                    WHERE NOT h.deleted AND p.content->>'namespace'=ANY(%s)
                      AND to_tsvector('english',concat_ws(' ',p.content->>'subject',p.content->>'relation',p.content->>'value')) @@ plainto_tsquery('english',%s)
                    ORDER BY p.confirmed_at DESC,p.id LIMIT %s)
                    UPDATE orbit_fact_proposal p SET last_used_at=now() FROM matches m WHERE p.id=m.id
                    RETURNING m.fact_id,m.revision,p.content,p.created_at,p.confirmed_at,p.last_used_at""",
                        (list(namespaces), args.text, args.limit),
                    )
                ).fetchall()
                return json.dumps(rows, default=str)

        return ToolBinding("memory.search_facts", MemoryQuery, read, RiskTier.READ)
