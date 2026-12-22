"""Bind tool discovery and calls to the identity supplied by the trusted host."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, IntEnum
from importlib.resources import files
from uuid import UUID

from cedarpy import PolicySet, is_authorized
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from mcp import types
from mcp.server import Server, ServerRequestContext
from psycopg import Error as DatabaseError
from pydantic import BaseModel, ConfigDict, ValidationError

from .approvals import ActionScope, ApprovalProof, review_digest
from .ledger import ApprovalLedger


class RiskTier(IntEnum):
    READ = 0
    LOCAL_WRITE = 1
    REVERSIBLE_EXTERNAL = 2
    IRREVERSIBLE = 3
    HUMAN_ONLY = 4


class ToolArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class RecoveryDecision(Enum):
    # The adapter confirms absence and still guarantees same-key deduplication.
    RETRY_SAME_KEY = "retry_same_key"


@dataclass(frozen=True)
class ToolBinding:
    name: str
    arguments: type[ToolArguments]
    handler: Callable[[ToolArguments], Awaitable[str]]
    tier: RiskTier = RiskTier.IRREVERSIBLE
    classify: Callable[[ToolArguments], RiskTier] | None = None
    write_handler: Callable[[ToolArguments, ActionScope], Awaitable[str]] | None = None
    lookup_receipt: (
        Callable[[ToolArguments, ActionScope], Awaitable[str | RecoveryDecision | None]]
        | None
    ) = None

    def __post_init__(self) -> None:
        if not isinstance(self.tier, RiskTier):
            raise TypeError("Tool registration requires a valid risk tier")


def tool_result(message: str, *, error: bool = True) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        structured_content={"status": message if error else "ok"},
        is_error=error,
    )


async def dispatch_approved(
    ledger: ApprovalLedger,
    decision: UUID,
    tool: ToolBinding,
    arguments: ToolArguments,
    scope: ActionScope,
) -> types.CallToolResult:
    if tool.write_handler is None:
        return tool_result("write_intent_recorded")
    try:
        receipt = await tool.write_handler(arguments, scope)
        if not await ledger.complete(decision, receipt):
            return tool_result("reconciliation_required")
    except Exception:  # noqa: BLE001 - provider outcome may already be committed
        return tool_result("reconciliation_required")
    return tool_result(receipt, error=False)


class Gateway:
    def __init__(
        self,
        tools: Sequence[ToolBinding],
        grants: Mapping[str, frozenset[str]],
        *,
        approval_key: Ed25519PublicKey | None = None,
        approval_ledger: ApprovalLedger | None = None,
    ) -> None:
        self._tools = {tool.name: tool for tool in tools}
        self._approval_key = approval_key
        self._approval_ledger = approval_ledger
        if len(self._tools) != len(tools):
            raise ValueError("Duplicate gateway tool name")
        self._grants = {agent: frozenset(names) for agent, names in grants.items()}
        self._policy = PolicySet.from_str(
            files(__package__).joinpath("grants.cedar").read_text(encoding="utf-8")
        )

    def _granted(self, agent: str, name: str) -> bool:
        principal = {"type": "Agent", "id": agent}
        entities = [
            {
                "uid": principal,
                "parents": [],
                "attrs": {
                    "grants": [
                        {"__entity": {"type": "Tool", "id": granted}}
                        for granted in self._grants.get(agent, ())
                    ]
                },
            }
        ]
        result = is_authorized(
            {
                "principal": principal,
                "action": {"type": "Action", "id": "accessTool"},
                "resource": {"type": "Tool", "id": name},
                "context": {},
            },
            self._policy,
            entities,
        )
        return result.allowed and not result.diagnostics.errors

    def for_agent(
        self,
        agent: str,
        *,
        scope: ActionScope | None = None,
        proof: ApprovalProof | None = None,
        required_digest: str | None = None,
    ) -> Server[None]:
        """Construct an in-process MCP endpoint after the host establishes agent identity."""

        async def list_tools(
            ctx: ServerRequestContext[None], params: types.PaginatedRequestParams | None
        ) -> types.ListToolsResult:
            return types.ListToolsResult(
                tools=[
                    types.Tool(
                        name=tool.name, input_schema=tool.arguments.model_json_schema()
                    )
                    for tool in self._tools.values()
                    if self._granted(agent, tool.name)
                ]
            )

        async def call_tool(
            ctx: ServerRequestContext[None], params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            tool = self._tools.get(params.name)
            if tool is None or not self._granted(agent, tool.name):
                return tool_result("denied")
            if tool.tier == RiskTier.HUMAN_ONLY:
                return tool_result("human_handoff")
            try:
                arguments = tool.arguments.model_validate(params.arguments or {})
            except ValidationError:
                return tool_result("invalid_arguments")
            tier: RiskTier = tool.tier
            if tool.classify is not None:
                try:
                    classified = tool.classify(arguments)
                except Exception:  # noqa: BLE001 - keep adapter exception details inside the gateway
                    return tool_result("classification_failed")
                if not isinstance(classified, RiskTier):
                    return tool_result("classification_failed")
                tier = max(classified, tier)
            if tier == RiskTier.HUMAN_ONLY:
                return tool_result("human_handoff")
            if required_digest is not None and tier < RiskTier.REVERSIBLE_EXTERNAL:
                return tool_result("review_changed")
            if tier >= RiskTier.REVERSIBLE_EXTERNAL:
                if scope is None:
                    return tool_result("approval_required")
                try:
                    document = scope.review_document(
                        agent, tool.name, tier, params.arguments or {}, arguments
                    )
                    digest = review_digest(document)
                except (TypeError, ValueError):
                    return tool_result("invalid_arguments")
                if required_digest is not None and required_digest != digest:
                    return tool_result("review_changed")
                presented = proof
                if (
                    presented is None
                    and self._approval_ledger is not None
                    and self._approval_key is not None
                ):
                    try:
                        presented = await self._approval_ledger.operator_proof(
                            scope, digest
                        )
                    except DatabaseError:
                        return tool_result("ledger_unavailable")
                if presented is None:
                    prompt = tool_result("approval_required")
                    prompt.structured_content = {
                        "status": "approval_required",
                        "action_digest": digest,
                    }
                    if self._approval_ledger is not None:
                        try:
                            (
                                decision_id,
                                state,
                                expires,
                            ) = await self._approval_ledger.request_review(
                                scope, document
                            )
                            if (
                                tier == RiskTier.REVERSIBLE_EXTERNAL
                                and tool.write_handler is not None
                            ):
                                if (
                                    state == "pending"
                                    and await self._approval_ledger.claim_standing(
                                        decision_id, scope, document
                                    )
                                ):
                                    return await dispatch_approved(
                                        self._approval_ledger,
                                        decision_id,
                                        tool,
                                        arguments,
                                        scope,
                                    )
                                if state == "claimed":
                                    saved_receipt = (
                                        await self._approval_ledger.standing_result(
                                            decision_id
                                        )
                                    )
                                    if saved_receipt is not None:
                                        return tool_result(saved_receipt, error=False)
                                    return tool_result("reconciliation_required")
                        except DatabaseError:
                            return tool_result("ledger_unavailable")
                        prompt.structured_content.update(
                            decision_id=str(decision_id),
                            review_state=state,
                            expires_at=expires.isoformat(),
                        )
                    return prompt
                if self._approval_key is None:
                    return tool_result("invalid_approval")
                decision = presented.verify(self._approval_key, digest)
                if decision is None:
                    return tool_result("invalid_approval")
                if self._approval_ledger is None:
                    return tool_result("idempotency_required")
                try:
                    claimed = await self._approval_ledger.claim(decision, scope, digest)
                    if not claimed and tool.write_handler is not None:
                        (
                            exists,
                            unresolved,
                            receipt,
                        ) = await self._approval_ledger.prior_outcome(
                            decision, scope, digest
                        )
                        if unresolved and tool.lookup_receipt is not None:
                            try:
                                outcome = await tool.lookup_receipt(arguments, scope)
                            except Exception:  # noqa: BLE001 - leave the intent pending
                                return tool_result("reconciliation_required")
                            if outcome is RecoveryDecision.RETRY_SAME_KEY:
                                if (
                                    tier != RiskTier.REVERSIBLE_EXTERNAL
                                    or not await self._approval_ledger.reserve_recovery(
                                        decision, scope, digest
                                    )
                                ):
                                    return tool_result("reconciliation_required")
                                if (
                                    presented.verify(self._approval_key, digest)
                                    != decision
                                ):
                                    return tool_result("invalid_approval")
                                claimed = True
                            else:
                                receipt = outcome
                            if (
                                receipt is not None
                                and not await self._approval_ledger.complete(
                                    decision, receipt
                                )
                            ):
                                return tool_result("reconciliation_required")
                        if receipt is not None:
                            return tool_result(receipt, error=False)
                        if exists and not claimed:
                            return tool_result("reconciliation_required")
                except DatabaseError:
                    return tool_result("ledger_unavailable")
                if not claimed:
                    return tool_result("approval_unavailable")
                return await dispatch_approved(
                    self._approval_ledger, decision, tool, arguments, scope
                )
            if tier == RiskTier.LOCAL_WRITE:
                if (
                    scope is None
                    or self._approval_ledger is None
                    or tool.write_handler is None
                ):
                    return tool_result("idempotency_required")
                try:
                    digest = scope.digest(
                        agent, tool.name, tier, params.arguments or {}, arguments
                    )
                except (TypeError, ValueError):
                    return tool_result("invalid_arguments")
                try:
                    status, saved = await self._approval_ledger.admit_local(
                        scope, digest
                    )
                except DatabaseError:
                    return tool_result("ledger_unavailable")
                if saved is not None:
                    return tool_result(saved, error=False)
                if status != "dispatch":
                    return tool_result(status)
                try:
                    receipt = await tool.write_handler(arguments, scope)
                    if not await self._approval_ledger.complete_local(
                        scope, digest, receipt
                    ):
                        return tool_result("reconciliation_required")
                except Exception:  # noqa: BLE001 - local effect may already exist
                    return tool_result("reconciliation_required")
                return tool_result(receipt, error=False)
            try:
                value = await tool.handler(arguments)
            except Exception:  # noqa: BLE001 - keep adapter exception details inside the gateway
                return tool_result("upstream_failed")
            return tool_result(value, error=False)

        return Server("orbit-gateway", on_list_tools=list_tools, on_call_tool=call_tool)
