import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import time
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import Client
from orbit_gateway.approvals import (
    AUDIENCE,
    ISSUER,
    ActionScope,
    ApprovalProof,
    sign_approval,
)
from orbit_gateway.ledger import ApprovalLedger
from orbit_gateway.server import Gateway, RiskTier, ToolArguments, ToolBinding
from psycopg import AsyncConnection


class Hold(ToolArguments):
    seat: str
    price: int


def test_signature_expiry_and_action_binding() -> None:
    key = Ed25519PrivateKey.generate()
    other = Ed25519PrivateKey.generate()
    now = int(time())
    identifier = uuid4()
    scope = ActionScope(uuid4(), uuid4(), "travel-v1")
    args = Hold(seat="14C", price=400)
    digest = scope.digest("travel", "hold", 2, args.model_dump(), args)
    proof = ApprovalProof(
        sign_approval(
            key, action_digest=digest, decision_id=identifier, expires_at=now + 60
        )
    )
    assert proof.verify(key.public_key(), digest) == identifier
    assert proof.verify(other.public_key(), digest) is None
    for altered in [
        replace(scope, task_id=uuid4()),
        replace(scope, operation_id=uuid4()),
        replace(scope, configuration_revision="travel-v2"),
    ]:
        assert (
            proof.verify(
                key.public_key(),
                altered.digest("travel", "hold", 2, args.model_dump(), args),
            )
            is None
        )
    for agent, tool, tier in [
        ("other", "hold", 2),
        ("travel", "book", 2),
        ("travel", "hold", 3),
    ]:
        assert (
            proof.verify(
                key.public_key(),
                scope.digest(agent, tool, tier, args.model_dump(), args),
            )
            is None
        )
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now - 120,
        "exp": now - 1,
        "jti": str(identifier),
        "action": digest,
    }
    changes: list[dict[str, str | int]] = [
        {},
        {"exp": now + 600},
        {"exp": now + 10, "aud": "wrong"},
    ]
    for change in changes:
        token = jwt.encode({**claims, **change}, key, algorithm="EdDSA")
        assert ApprovalProof(token).verify(key.public_key(), digest) is None
    with pytest.raises(ValueError, match="expiry"):
        sign_approval(
            key, action_digest=digest, decision_id=identifier, expires_at=now - 1
        )


async def check_gate(conninfo: str | None = None, mode: str = "held") -> None:
    key = Ed25519PrivateKey.generate()
    calls = 0

    async def hold(args: ToolArguments) -> str:
        nonlocal calls
        calls += 1
        return "created"

    scope = ActionScope(uuid4(), uuid4(), "travel-v1")
    issued_holds: list[ActionScope] = []

    async def create_hold(args: ToolArguments, approved_scope: ActionScope) -> str:
        issued_holds.append(approved_scope)
        if mode == "lost_response":
            raise TimeoutError
        return "hold-14C"

    gateway = Gateway(
        [
            ToolBinding(
                "flights.hold",
                Hold,
                hold,
                RiskTier.REVERSIBLE_EXTERNAL,
                write_handler=create_hold if mode != "held" else None,
            )
        ],
        {"travel": frozenset({"flights.hold"})},
        approval_key=key.public_key(),
        approval_ledger=ApprovalLedger(conninfo) if conninfo else None,
    )
    async with Client(gateway.for_agent("travel", scope=scope)) as client:
        prompt = await client.call_tool("flights.hold", {"seat": "14C", "price": 400})
        assert prompt.structured_content["status"] == "approval_required"
        digest = prompt.structured_content["action_digest"]
    decision = uuid4()
    if conninfo:
        decision = UUID(prompt.structured_content["decision_id"])
        assert prompt.structured_content["review_state"] == "pending"
        async with Client(gateway.for_agent("travel", scope=scope)) as client:
            replay_prompt = await client.call_tool(
                "flights.hold", {"price": 400, "seat": "14C"}
            )
            assert replay_prompt.structured_content == prompt.structured_content
            edited = await client.call_tool(
                "flights.hold", {"price": 401, "seat": "14C"}
            )
            assert edited.structured_content["decision_id"] != str(decision)
        async with await AsyncConnection.connect(conninfo) as db:
            rows = await db.execute(
                "SELECT review_document FROM orbit_approval WHERE decision_id=%s",
                (decision,),
            )
            row = await rows.fetchone()
            assert row is not None
            record = json.loads(row[0])
            assert (
                record["validated"] == record["input"] == {"price": 400, "seat": "14C"}
            )
            assert record["agent"] == "travel" and record["tool"] == "flights.hold"
            await db.execute(
                "SELECT orbit_settle_approval(%s,%s,true)", (decision, digest)
            )
            await db.execute(
                "SELECT orbit_settle_approval(%s,%s,false)",
                (
                    UUID(edited.structured_content["decision_id"]),
                    edited.structured_content["action_digest"],
                ),
            )
        async with Client(gateway.for_agent("travel", scope=scope)) as client:
            rejected = await client.call_tool(
                "flights.hold", {"price": 401, "seat": "14C"}
            )
            assert (
                rejected.structured_content["decision_id"]
                == edited.structured_content["decision_id"]
            )
            assert rejected.structured_content["review_state"] == "rejected"
    proof = ApprovalProof(
        sign_approval(
            key,
            action_digest=digest,
            decision_id=decision,
            expires_at=int(time()) + 120,
        )
    )
    outcomes = {
        "held": ("write_intent_recorded", "approval_unavailable"),
        "success": ("ok", "ok"),
        "lost_response": ("reconciliation_required", "reconciliation_required"),
    }
    initial, replay = outcomes[mode] if conninfo else ("idempotency_required",) * 2
    for price, status in [(401, "invalid_approval"), (400, initial), (400, replay)]:
        async with Client(
            gateway.for_agent("travel", scope=scope, proof=proof)
        ) as client:
            result = await client.call_tool(
                "flights.hold", {"price": price, "seat": "14C"}
            )
            assert result.structured_content == {"status": status}
            assert bool(result.is_error) == (status != "ok")
            if status == "ok":
                assert result.content[0].model_dump()["text"] == "hold-14C"
    assert issued_holds == ([scope] if conninfo and mode != "held" else [])
    assert calls == 0
    if conninfo:
        async with await AsyncConnection.connect(conninfo) as db:
            rows = await db.execute(
                "SELECT task_id,operation_id,action_digest FROM orbit_write_intent "
                "WHERE decision_id=%s",
                (decision,),
            )
            assert await rows.fetchall() == [
                (scope.task_id, scope.operation_id, digest)
            ]


def test_approval_verification_precedes_write_admission() -> None:
    asyncio.run(check_gate())


@pytest.mark.parametrize("mode", ["held", "success", "lost_response"])
def test_gateway_commits_exact_approved_intent(mode: str) -> None:
    if not (conninfo := os.getenv("ORBIT_TEST_DB_DSN")):
        pytest.skip("Requires a disposable PostgreSQL approval ledger")
    asyncio.run(check_gate(conninfo, mode))


def test_local_write_replay_and_uncertain_result(tmp_path: Path) -> None:
    if not (conninfo := os.getenv("ORBIT_TEST_DB_DSN")):
        pytest.skip("Requires a disposable PostgreSQL approval ledger")
    asyncio.run(check_local_write(conninfo, tmp_path / "notes"))


def test_expiring_standing_rules() -> None:
    if not (conninfo := os.getenv("ORBIT_TEST_DB_DSN")):
        pytest.skip("Requires a disposable PostgreSQL approval ledger")
    asyncio.run(check_standing_rules(conninfo))


async def check_standing_rules(conninfo: str) -> None:
    ledger = ApprovalLedger(conninfo)
    scope = ActionScope(uuid4(), uuid4(), "travel-v1")
    calls: list[UUID] = []

    async def read(args: ToolArguments) -> str:
        raise AssertionError("Unexpected read handler")

    async def hold(args: ToolArguments, target: ActionScope) -> str:
        calls.append(target.operation_id)
        return "held"

    gateway = Gateway(
        [
            ToolBinding(
                "hold", Hold, read, RiskTier.REVERSIBLE_EXTERNAL, write_handler=hold
            )
        ],
        {"travel": frozenset({"hold"})},
        approval_ledger=ledger,
    )

    async def invoke(target: ActionScope, price: int = 400) -> dict[str, object]:
        async with Client(gateway.for_agent("travel", scope=target)) as client:
            result = await client.call_tool("hold", {"price": price, "seat": "14C"})
            return dict(result.structured_content)

    review = await invoke(scope)
    decision = UUID(str(review["decision_id"]))
    rejected_scope = replace(scope, operation_id=uuid4())
    rejected_review = await invoke(rejected_scope)
    expires = datetime.now(UTC) + timedelta(minutes=5)
    with pytest.raises(ValueError):
        await ledger.create_standing_rule(decision, expires)
    async with await AsyncConnection.connect(conninfo) as connection:
        await connection.execute(
            "SELECT orbit_settle_approval(%s,%s,true)",
            (decision, str(review["action_digest"])),
        )
        await connection.execute(
            "SELECT orbit_settle_approval(%s,%s,false)",
            (
                UUID(str(rejected_review["decision_id"])),
                str(rejected_review["action_digest"]),
            ),
        )
    rule = await ledger.create_standing_rule(decision, expires)
    assert (await invoke(rejected_scope))["review_state"] == "rejected"
    operation = replace(scope, operation_id=uuid4())
    assert (await invoke(operation, 401))["status"] == "approval_required"
    assert (await invoke(replace(operation, task_id=uuid4())))[
        "status"
    ] == "approval_required"
    assert (await invoke(replace(operation, configuration_revision="v2")))[
        "status"
    ] == "approval_required"
    assert (await invoke(operation))["status"] == "ok"
    assert (await invoke(operation))["status"] == "ok"
    await ledger.revoke_standing_rule(rule)
    assert (await invoke(replace(scope, operation_id=uuid4())))[
        "status"
    ] == "approval_required"
    expired = await ledger.create_standing_rule(decision, expires)
    async with await AsyncConnection.connect(conninfo) as connection:
        await connection.execute(
            "UPDATE orbit_standing_rule SET expires_at=now() WHERE rule_id=%s",
            (expired,),
        )
    assert (await invoke(replace(scope, operation_id=uuid4())))[
        "status"
    ] == "approval_required"
    assert calls == [operation.operation_id]


async def check_local_write(conninfo: str, notes: Path) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def read(args: ToolArguments) -> str:
        raise AssertionError("Unexpected read handler")

    async def append(args: ToolArguments, scope: ActionScope) -> str:
        with notes.open("a", encoding="utf-8") as stream:
            stream.write(f"{scope.operation_id}\n")
        started.set()
        await release.wait()
        if isinstance(args, Hold) and args.price == 0:
            raise TimeoutError
        return "saved"

    gateway = Gateway(
        [ToolBinding("note", Hold, read, RiskTier.LOCAL_WRITE, write_handler=append)],
        {"writer": frozenset({"note"})},
        approval_ledger=ApprovalLedger(conninfo),
    )
    scope = ActionScope(uuid4(), uuid4(), "notes-v1")

    async def invoke(target: ActionScope, price: int) -> str:
        async with Client(gateway.for_agent("writer", scope=target)) as client:
            response = await client.call_tool("note", {"seat": "14C", "price": price})
            if not response.is_error:
                assert response.content[0].model_dump()["text"] == "saved"
            return str(response.structured_content["status"])

    writer = asyncio.create_task(invoke(scope, 1))
    try:
        await asyncio.wait_for(started.wait(), 10)
        assert await invoke(scope, 1) == "reconciliation_required"
        assert await invoke(scope, 2) == "idempotency_conflict"
    finally:
        release.set()
    assert await writer == "ok"
    assert await invoke(scope, 1) == "ok"
    uncertain = replace(scope, operation_id=uuid4())
    assert await invoke(uncertain, 0) == "reconciliation_required"
    assert await invoke(uncertain, 0) == "reconciliation_required"
    assert notes.read_text().splitlines() == [
        str(scope.operation_id),
        str(uncertain.operation_id),
    ]
