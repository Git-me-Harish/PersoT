"""Bind a short-lived operator decision to the exact gateway invocation."""

import hashlib
import json
from dataclasses import dataclass, field
from time import time
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel

ISSUER = "orbit.approvals.v1"
AUDIENCE = "orbit.gateway.v1"
MAX_LIFETIME_SECONDS = 300


@dataclass(frozen=True)
class ActionScope:
    task_id: UUID
    operation_id: UUID
    # Host-owned revision identifying the active tool configuration and grant context.
    configuration_revision: str

    def review_document(
        self,
        agent: str,
        tool: str,
        tier: int,
        raw: dict[str, object],
        arguments: BaseModel,
    ) -> str:
        record = {
            "schema": "orbit.approval.action/v1",
            "task": str(self.task_id),
            "operation": str(self.operation_id),
            "configuration": self.configuration_revision,
            "agent": agent,
            "tool": tool,
            "tier": tier,
            "input": raw,
            "validated": arguments.model_dump(mode="json"),
        }
        return json.dumps(
            record, sort_keys=True, separators=(",", ":"), allow_nan=False
        )

    def digest(
        self,
        agent: str,
        tool: str,
        tier: int,
        raw: dict[str, object],
        arguments: BaseModel,
    ) -> str:
        return review_digest(self.review_document(agent, tool, tier, raw, arguments))


def review_digest(document: str) -> str:
    return hashlib.sha256(document.encode()).hexdigest()


def sign_approval(
    key: Ed25519PrivateKey, *, action_digest: str, decision_id: UUID, expires_at: int
) -> str:
    """Called by the trusted decision service only after recording operator consent."""
    now = int(time())
    if not now < expires_at <= now + MAX_LIFETIME_SECONDS:
        raise ValueError("Approval expiry must be within the configured lifetime")
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": expires_at,
            "jti": str(decision_id),
            "action": action_digest,
        },
        key,
        algorithm="EdDSA",
    )


@dataclass(frozen=True)
class ApprovalProof:
    token: str = field(repr=False)

    def verify(self, key: Ed25519PublicKey, action_digest: str) -> UUID | None:
        try:
            claims = jwt.decode(
                self.token,
                key,
                algorithms=["EdDSA"],
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["iss", "aud", "iat", "exp", "jti", "action"]},
            )
            issued, expiry = claims["iat"], claims["exp"]
            if (
                type(issued) is not int
                or type(expiry) is not int
                or not 0 < expiry - issued <= MAX_LIFETIME_SECONDS
            ):
                return None
            if claims["action"] != action_digest:
                return None
            return UUID(claims["jti"])
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
            return None
