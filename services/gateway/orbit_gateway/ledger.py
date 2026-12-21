"""Record a verified approval and write intent in the same database transaction."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection

from .approvals import MAX_LIFETIME_SECONDS, ActionScope, review_digest


@dataclass(frozen=True)
class ApprovalLedger:
    conninfo: str = field(repr=False)

    async def admit_local(
        self, scope: ActionScope, digest: str
    ) -> tuple[str, str | None]:
        key = (scope.task_id, scope.operation_id)
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "INSERT INTO orbit_write_intent (task_id,operation_id,action_digest) "
                "VALUES (%s,%s,%s) ON CONFLICT (task_id,operation_id) DO NOTHING "
                "RETURNING operation_id",
                (*key, digest),
            )
            if await cursor.fetchone() is not None:
                return "dispatch", None
            cursor = await connection.execute(
                "SELECT CASE WHEN local_completed_at > now()-interval '24 hours' "
                "THEN local_receipt END FROM orbit_write_intent WHERE task_id=%s "
                "AND operation_id=%s AND action_digest=%s AND decision_id IS NULL",
                (*key, digest),
            )
            row = await cursor.fetchone()
            if row is None:
                return "idempotency_conflict", None
            return (
                ("ok", row[0])
                if row[0] is not None
                else ("reconciliation_required", None)
            )

    async def complete_local(
        self, scope: ActionScope, digest: str, receipt: str
    ) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "UPDATE orbit_write_intent SET local_receipt=%s,local_completed_at=clock_timestamp() "
                "WHERE task_id=%s AND operation_id=%s AND action_digest=%s AND decision_id IS NULL "
                "AND local_completed_at IS NULL RETURNING operation_id",
                (receipt, scope.task_id, scope.operation_id, digest),
            )
            return await cursor.fetchone() is not None

    async def request_review(
        self, scope: ActionScope, document: str
    ) -> tuple[UUID, str, datetime]:
        digest = review_digest(document)
        async with await AsyncConnection.connect(self.conninfo) as connection:
            await connection.execute(
                "INSERT INTO orbit_approval (decision_id, task_id, operation_id, action_digest, "
                "expires_at, review_document) VALUES (gen_random_uuid(), %s, %s, %s, "
                "clock_timestamp()+make_interval(secs => %s), %s) "
                "ON CONFLICT (task_id,operation_id,action_digest) WHERE review_document IS NOT NULL "
                "DO NOTHING",
                (
                    scope.task_id,
                    scope.operation_id,
                    digest,
                    MAX_LIFETIME_SECONDS,
                    document,
                ),
            )
            cursor = await connection.execute(
                "SELECT decision_id, CASE WHEN state IN ('pending','approved') "
                "AND expires_at <= clock_timestamp() "
                "THEN 'expired' ELSE state END, expires_at FROM orbit_approval "
                "WHERE task_id=%s AND operation_id=%s AND action_digest=%s AND review_document=%s",
                (scope.task_id, scope.operation_id, digest, document),
            )
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("Stored approval review is unavailable")
            return row[0], row[1], row[2]

    async def claim(self, decision: UUID, scope: ActionScope, digest: str) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT orbit_claim_approval(%s, %s, %s, %s)",
                (decision, scope.task_id, scope.operation_id, digest),
            )
            row = await cursor.fetchone()
            return row is not None and row[0] is True

    async def reserve_recovery(
        self, decision: UUID, scope: ActionScope, digest: str
    ) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "UPDATE orbit_write_intent i SET recovery_started_at=clock_timestamp() "
                "FROM orbit_approval a WHERE a.decision_id=i.decision_id "
                "AND i.decision_id=%s AND i.task_id=%s AND i.operation_id=%s "
                "AND i.action_digest=%s AND i.recovery_started_at IS NULL "
                "AND i.recorded_at > clock_timestamp()-interval '24 hours' "
                "AND a.state='claimed' AND a.expires_at>clock_timestamp() "
                "AND NOT EXISTS (SELECT 1 FROM orbit_write_result r "
                "WHERE r.decision_id=i.decision_id) RETURNING i.operation_id",
                (decision, scope.task_id, scope.operation_id, digest),
            )
            return await cursor.fetchone() is not None

    async def complete(self, decision: UUID, receipt: str) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "INSERT INTO orbit_write_result (decision_id,receipt) VALUES (%s,%s) "
                "ON CONFLICT (decision_id) DO NOTHING RETURNING decision_id",
                (decision, receipt),
            )
            if await cursor.fetchone() is not None:
                return True
            cursor = await connection.execute(
                "SELECT 1 FROM orbit_write_result WHERE decision_id=%s AND receipt=%s "
                "AND completed_at > now()-interval '24 hours'",
                (decision, receipt),
            )
            return await cursor.fetchone() is not None

    async def prior_outcome(
        self, decision: UUID, scope: ActionScope, digest: str
    ) -> tuple[bool, bool, str | None]:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT r.decision_id IS NULL, CASE WHEN r.completed_at > now()-interval "
                "'24 hours' THEN r.receipt END FROM orbit_write_intent i "
                "LEFT JOIN orbit_write_result r ON r.decision_id=i.decision_id "
                "WHERE i.decision_id=%s AND i.task_id=%s AND i.operation_id=%s "
                "AND i.action_digest=%s",
                (decision, scope.task_id, scope.operation_id, digest),
            )
            row = await cursor.fetchone()
            return (False, False, None) if row is None else (True, row[0], row[1])
