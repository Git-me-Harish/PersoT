"""Passkey settlement of a single host-selected action."""

import asyncio
import hashlib
from collections.abc import Callable
from contextlib import AsyncExitStack
from time import time
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from orbit_gateway.approvals import MAX_LIFETIME_SECONDS, sign_approval
from psycopg import AsyncConnection
from webauthn import (
    generate_authentication_options,
    options_to_json,
    verify_authentication_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Orbit action review</title>
<main><h1>Review requested action</h1><pre id="action"></pre>
<button disabled id="approve">Approve</button> <button disabled id="reject">Reject</button>
<p role="status" id="status"></p></main><script src="/enroll.js"></script></html>"""
SCRIPT = """
const ticket = location.hash.slice(1);
history.replaceState(null, '', '/');
const statusText = document.querySelector('#status');
const buttons = document.querySelectorAll('button');
async function post(path, body) {
  const response = await fetch(path, {method:'POST', headers:{
    Authorization:'Bearer '+ticket, 'Content-Type':'application/json'}, body:JSON.stringify(body)});
  if (!response.ok) throw new Error('Review unavailable. Reopen the action from the host.');
  return response;
}
async function load() {
  const review = await (await post('/review', {})).json();
  document.querySelector('#action').textContent = review.document;
  for (const button of buttons) {
    button.disabled = false;
    button.onclick = async () => {
      buttons.forEach(b => b.disabled = true);
      try {
        const opts = await (await post('/options/'+button.id, {digest:review.digest})).json();
        const credential = await navigator.credentials.get({
          publicKey:PublicKeyCredential.parseRequestOptionsFromJSON(opts)});
        await post('/finish', credential.toJSON());
        statusText.textContent = button.id === 'approve' ? 'Action approved.' : 'Action rejected.';
      } catch(error) {statusText.textContent = error.message;}
    };
  }
}
load().catch(error => statusText.textContent = error.message);
"""


def add_routes(
    app: FastAPI,
    dsn: str,
    decision: UUID,
    rp: str,
    origin: str,
    authorize: Callable[[Request], None],
    headers: dict[str, str],
    signing_key: Ed25519PrivateKey | None = None,
    tracer: trace.Tracer | None = None,
) -> None:
    pending: tuple[bytes, str, bool, str | None] | None = None
    lock = asyncio.Lock()
    operator_tracer = (
        tracer if tracer is not None else trace.get_tracer("orbit.operator")
    )

    async def current() -> tuple[str, str, str | None]:
        async with await AsyncConnection.connect(dsn) as db:
            row = await (
                await db.execute(
                    "SELECT review_document,action_digest,traceparent FROM orbit_approval WHERE decision_id=%s "
                    "AND state='pending' AND expires_at>clock_timestamp() AND review_document IS NOT NULL",
                    (decision,),
                )
            ).fetchone()
        if row is None or hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise HTTPException(409, "Review unavailable")
        return row[0], row[1], row[2]

    @app.post("/review")
    async def show(request: Request) -> JSONResponse:
        authorize(request)
        document, digest, _ = await current()
        return JSONResponse({"document": document, "digest": digest}, headers=headers)

    @app.post("/options/{choice}")
    async def options(choice: str, request: Request) -> Response:
        nonlocal pending
        async with lock:
            authorize(request)
            _, digest, parent = await current()
            if choice not in ("approve", "reject") or (await request.json()) != {
                "digest": digest
            }:
                raise HTTPException(409, "Review changed")
            async with await AsyncConnection.connect(dsn) as db:
                keys = await (
                    await db.execute(
                        "SELECT credential_id FROM orbit_operator_passkey WHERE revoked_at IS NULL"
                    )
                ).fetchall()
            if not keys:
                raise HTTPException(409, "Enroll an operator passkey")
            options = generate_authentication_options(
                rp_id=rp,
                allow_credentials=[
                    PublicKeyCredentialDescriptor(id=r[0]) for r in keys
                ],
                user_verification=UserVerificationRequirement.REQUIRED,
            )
            pending = options.challenge, digest, choice == "approve", parent
            return Response(
                options_to_json(options), media_type="application/json", headers=headers
            )

    @app.post("/finish")
    async def finish(request: Request) -> Response:
        nonlocal pending
        async with lock, AsyncExitStack() as spans:
            authorize(request)
            if pending is None:
                raise HTTPException(409, "Start a decision first")
            (challenge, digest, approved, parent), pending = pending, None
            propagator = TraceContextTextMapPropagator()
            span = spans.enter_context(
                operator_tracer.start_as_current_span(
                    "orbit.operator.settle",
                    context=propagator.extract({"traceparent": parent})
                    if parent
                    else None,
                    attributes={
                        "orbit.decision_id": str(decision),
                        "orbit.outcome": "unsettled",
                    },
                    record_exception=False,
                    set_status_on_exception=False,
                )
            )
            carrier: dict[str, str] = {}
            propagator.inject(carrier)
            async with await AsyncConnection.connect(dsn) as db:
                try:
                    credential = parse_authentication_credential_json(
                        (await request.body()).decode()
                    )
                    key = await (
                        await db.execute(
                            "SELECT public_key,sign_count FROM orbit_operator_passkey WHERE credential_id=%s "
                            "AND revoked_at IS NULL FOR UPDATE",
                            (credential.raw_id,),
                        )
                    ).fetchone()
                    if key is None:
                        raise HTTPException(403, "Unknown operator credential")
                    verified = verify_authentication_response(
                        credential=credential,
                        expected_challenge=challenge,
                        expected_origin=origin,
                        expected_rp_id=rp,
                        credential_public_key=key[0],
                        credential_current_sign_count=key[1],
                        require_user_verification=True,
                    )
                except (ValueError, WebAuthnException, TypeError, KeyError):
                    raise HTTPException(403, "Invalid passkey response") from None
                result = await (
                    await db.execute(
                        "SELECT orbit_settle_approval(%s,%s,%s)",
                        (decision, digest, approved),
                    )
                ).fetchone()
                if result != (True,):
                    raise HTTPException(409, "Decision has expired or settled")
                token = None
                if approved and signing_key is not None:
                    expiry = await (
                        await db.execute(
                            "SELECT expires_at FROM orbit_approval WHERE decision_id=%s",
                            (decision,),
                        )
                    ).fetchone()
                    assert expiry is not None
                    try:
                        token = sign_approval(
                            signing_key,
                            action_digest=digest,
                            decision_id=decision,
                            expires_at=min(
                                int(expiry[0].timestamp()),
                                int(time()) + MAX_LIFETIME_SECONDS,
                            ),
                        )
                    except ValueError:
                        raise HTTPException(409, "Approval expired") from None
                await db.execute(
                    "UPDATE orbit_approval SET operator_credential=%s,operator_proof=%s,"
                    "settlement_traceparent=%s WHERE decision_id=%s",
                    (credential.raw_id, token, carrier.get("traceparent"), decision),
                )
                await db.execute(
                    "UPDATE orbit_operator_passkey SET sign_count=%s WHERE credential_id=%s",
                    (verified.new_sign_count, credential.raw_id),
                )
            span.set_attribute("orbit.outcome", "approved" if approved else "rejected")
            span.add_event("decision.committed")
            return Response(status_code=204, headers=headers)
