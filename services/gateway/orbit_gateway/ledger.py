"""Record a verified approval and write intent in the same database transaction."""

from dataclasses import dataclass, field
from uuid import UUID

from psycopg import AsyncConnection

from .approvals import ActionScope


@dataclass(frozen=True)
class ApprovalLedger:
    conninfo: str = field(repr=False)

    async def claim(self, decision: UUID, scope: ActionScope, digest: str) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT orbit_claim_approval(%s, %s, %s, %s)",
                (decision, scope.task_id, scope.operation_id, digest),
            )
            row = await cursor.fetchone()
            return row is not None and row[0] is True
