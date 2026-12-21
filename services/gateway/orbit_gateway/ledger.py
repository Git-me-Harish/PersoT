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

    async def complete(self, decision: UUID, receipt: str) -> None:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            await connection.execute(
                "INSERT INTO orbit_write_result (decision_id,receipt) VALUES (%s,%s)",
                (decision, receipt),
            )

    async def prior_outcome(
        self, decision: UUID, scope: ActionScope, digest: str
    ) -> tuple[bool, str | None]:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT r.receipt FROM orbit_write_intent i LEFT JOIN orbit_write_result r "
                "ON r.decision_id=i.decision_id AND r.completed_at > now()-interval '24 hours' "
                "WHERE i.decision_id=%s AND i.task_id=%s AND i.operation_id=%s "
                "AND i.action_digest=%s",
                (decision, scope.task_id, scope.operation_id, digest),
            )
            row = await cursor.fetchone()
            return (False, None) if row is None else (True, row[0])
