"""Record a verified approval and write intent in the same database transaction."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from psycopg import AsyncConnection

from .approvals import MAX_LIFETIME_SECONDS, ActionScope, ApprovalProof, review_digest


def standing_scope(document: str) -> str:
    record = json.loads(document)
    if record["schema"] != "orbit.approval.action/v1" or record["tier"] != 2:
        raise ValueError("Standing approvals require a reviewed Tier 2 action")
    del record["operation"]
    return review_digest(
        json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
    )


@dataclass(frozen=True)
class ApprovalLedger:
    conninfo: str = field(repr=False)

    async def operator_proof(
        self, scope: ActionScope, digest: str
    ) -> ApprovalProof | None:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            row = await (
                await connection.execute(
                    "SELECT a.operator_proof FROM orbit_approval a JOIN orbit_operator_passkey p "
                    "ON a.operator_credential=p.credential_id WHERE a.task_id=%s AND a.operation_id=%s "
                    "AND a.action_digest=%s AND a.state IN ('approved','claimed') AND p.revoked_at IS NULL "
                    "AND a.expires_at>clock_timestamp() AND a.operator_proof IS NOT NULL",
                    (scope.task_id, scope.operation_id, digest),
                )
            ).fetchone()
            return ApprovalProof(row[0]) if row else None

    async def create_standing_rule(self, source: UUID, expires: datetime) -> UUID:
        """Trusted operator service only. A rule applies to identical actions in this task."""
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT review_document FROM orbit_approval WHERE decision_id=%s "
                "AND review_document IS NOT NULL AND state IN ('approved','claimed') "
                "AND rule_id IS NULL",
                (source,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise ValueError("An explicitly approved review is required")
            cursor = await connection.execute(
                "INSERT INTO orbit_standing_rule(source_decision,scope_digest,expires_at) "
                "SELECT %s,%s,%s WHERE isfinite(%s::timestamptz) AND %s > clock_timestamp() "
                "RETURNING rule_id",
                (source, standing_scope(row[0]), expires, expires, expires),
            )
            row = await cursor.fetchone()
            if row is None:
                raise ValueError("Standing approval needs a future expiry")
            return UUID(str(row[0]))

    async def revoke_standing_rule(self, rule: UUID) -> None:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            await connection.execute(
                "UPDATE orbit_standing_rule SET revoked_at=clock_timestamp() "
                "WHERE rule_id=%s AND revoked_at IS NULL",
                (rule,),
            )

    async def standing_result(self, decision: UUID) -> str | None:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT w.receipt FROM orbit_write_result w JOIN orbit_approval a USING(decision_id) "
                "JOIN orbit_standing_rule r USING(rule_id) WHERE w.decision_id=%s AND "
                "w.completed_at>now()-interval '24 hours' AND r.expires_at>clock_timestamp() "
                "AND r.revoked_at IS NULL",
                (decision,),
            )
            row = await cursor.fetchone()
            return str(row[0]) if row else None

    async def claim_standing(
        self, decision: UUID, scope: ActionScope, document: str
    ) -> bool:
        async with await AsyncConnection.connect(self.conninfo) as connection:
            cursor = await connection.execute(
                "SELECT rule_id FROM orbit_standing_rule WHERE scope_digest=%s "
                "AND revoked_at IS NULL AND expires_at>clock_timestamp() "
                "ORDER BY expires_at,rule_id LIMIT 1 FOR SHARE",
                (standing_scope(document),),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            cursor = await connection.execute(
                "UPDATE orbit_approval a SET state='approved',decided_at=clock_timestamp(), "
                "rule_id=r.rule_id FROM orbit_standing_rule r WHERE a.decision_id=%s "
                "AND a.state='pending' AND a.review_document=%s AND r.rule_id=%s "
                "AND r.expires_at>clock_timestamp() AND r.revoked_at IS NULL RETURNING a.decision_id",
                (decision, document, row[0]),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT orbit_claim_approval(%s,%s,%s,%s)",
                (decision, scope.task_id, scope.operation_id, review_digest(document)),
            )
            row = await cursor.fetchone()
            if row is None or row[0] is not True:
                await connection.rollback()
                return False
            return True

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
        carrier: dict[str, str] = {}
        TraceContextTextMapPropagator().inject(carrier)
        async with await AsyncConnection.connect(self.conninfo) as connection:
            await connection.execute(
                "INSERT INTO orbit_approval (decision_id, task_id, operation_id, action_digest, "
                "expires_at, review_document,traceparent) VALUES (gen_random_uuid(), %s, %s, %s, "
                "clock_timestamp()+make_interval(secs => %s), %s,%s) "
                "ON CONFLICT (task_id,operation_id,action_digest) WHERE review_document IS NOT NULL "
                "DO NOTHING",
                (
                    scope.task_id,
                    scope.operation_id,
                    digest,
                    MAX_LIFETIME_SECONDS,
                    document,
                    carrier.get("traceparent"),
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
