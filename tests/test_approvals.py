import asyncio
from dataclasses import replace
from time import time
from uuid import uuid4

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
from orbit_gateway.server import Gateway, RiskTier, ToolArguments, ToolBinding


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


async def check_gate() -> None:
    key = Ed25519PrivateKey.generate()
    calls = 0

    async def hold(args: ToolArguments) -> str:
        nonlocal calls
        calls += 1
        return "created"

    scope = ActionScope(uuid4(), uuid4(), "travel-v1")
    gateway = Gateway(
        [ToolBinding("flights.hold", Hold, hold, RiskTier.REVERSIBLE_EXTERNAL)],
        {"travel": frozenset({"flights.hold"})},
        approval_key=key.public_key(),
    )
    async with Client(gateway.for_agent("travel", scope=scope)) as client:
        prompt = await client.call_tool("flights.hold", {"seat": "14C", "price": 400})
        assert prompt.structured_content["status"] == "approval_required"
        digest = prompt.structured_content["action_digest"]
    proof = ApprovalProof(
        sign_approval(
            key, action_digest=digest, decision_id=uuid4(), expires_at=int(time()) + 120
        )
    )
    async with Client(gateway.for_agent("travel", scope=scope, proof=proof)) as client:
        for price, status in [
            (401, "invalid_approval"),
            (400, "idempotency_required"),
            (400, "idempotency_required"),
        ]:
            result = await client.call_tool(
                "flights.hold", {"price": price, "seat": "14C"}
            )
            assert result.is_error and result.structured_content == {"status": status}
    assert calls == 0


def test_approval_verification_precedes_write_admission() -> None:
    asyncio.run(check_gate())
