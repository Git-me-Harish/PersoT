"""Host-owned Temporal activity for an operator decision. Only its ID enters history."""

import json
from uuid import UUID

from mcp import Client
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from orbit_gateway.approvals import ActionScope, review_digest
from orbit_gateway.server import Gateway
from psycopg import AsyncConnection
from temporalio import activity


class ResumeApproval:
    def __init__(self, dsn: str, gateway: Gateway, configuration_revision: str) -> None:
        self.dsn = dsn
        self.gateway = gateway
        self.configuration_revision = configuration_revision

    @activity.defn(name="orbit.approval.resume.v1")
    async def resume(self, decision_id: str) -> str:
        async with await AsyncConnection.connect(self.dsn) as db:
            row = await (
                await db.execute(
                    "SELECT task_id,operation_id,action_digest,review_document,state,"
                    "expires_at<=clock_timestamp(),operator_proof IS NOT NULL,"
                    "COALESCE(settlement_traceparent,traceparent) FROM orbit_approval "
                    "WHERE decision_id=%s",
                    (UUID(decision_id),),
                )
            ).fetchone()
        if row is None or row[3] is None or review_digest(row[3]) != row[2]:
            return "review_unavailable"
        task, operation, digest, document, state, expired, signed, traceparent = row
        if state == "rejected":
            return "rejected"
        if expired:
            return "expired"
        if state == "pending":
            return "pending"
        if not signed:
            return "proof_unavailable"
        action = json.loads(document)
        if action["configuration"] != self.configuration_revision:
            return "configuration_changed"
        scope = ActionScope(task, operation, self.configuration_revision)
        if action["task"] != str(task) or action["operation"] != str(operation):
            return "review_unavailable"
        async with Client(
            self.gateway.for_agent(
                action["agent"],
                scope=scope,
                required_digest=digest,
                parent_context=TraceContextTextMapPropagator().extract(
                    {"traceparent": traceparent}
                )
                if traceparent
                else None,
            )
        ) as client:
            result = await client.call_tool(action["tool"], action["input"])
            return str(result.structured_content["status"])
