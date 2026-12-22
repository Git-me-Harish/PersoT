"""Host-authorized, loopback-only enrollment for the single Orbit operator."""

import argparse
import asyncio
import os
import secrets
import socket
import sys
from time import monotonic
from uuid import UUID

import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from opentelemetry.trace import Tracer
from psycopg import AsyncConnection
from starlette.middleware.trustedhost import TrustedHostMiddleware
from webauthn import (
    generate_registration_options,
    options_to_json,
    verify_registration_response,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from . import review

RP_ID = "localhost"
ORIGIN = "http://localhost:8765"
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Orbit passkey enrollment</title>
<main><h1>Enroll your Orbit passkey</h1><button id="enroll">Create passkey</button>
<p role="status" id="status"></p></main><script src="/enroll.js"></script></html>"""
SCRIPT = """
const ticket = location.hash.slice(1);
history.replaceState(null, '', '/');
async function post(path, body) {
  const res = await fetch(path, {method:'POST', headers:{
    Authorization:'Bearer '+ticket, 'Content-Type':'application/json'}, body:JSON.stringify(body)});
  if (!res.ok) throw new Error('Enrollment failed. Start a new enrollment from the host.');
  return res;
}
document.querySelector('#enroll').onclick = async function() {
  this.disabled = true;
  const status = document.querySelector('#status');
  try {
    const options = await (await post('/options', {})).json();
    const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options);
    const credential = await navigator.credentials.create({publicKey});
    await post('/finish', credential.toJSON());
    status.textContent = 'Passkey enrolled. You can close this page.';
  } catch (error) {status.textContent = error.message; this.disabled = false;}
};
"""


def enrollment_app(
    conninfo: str,
    ticket: str,
    decision: UUID | None = None,
    *,
    tracer: Tracer | None = None,
) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[RP_ID])
    deadline = monotonic() + 300
    challenge: bytes | None = None
    finished = False
    lock = asyncio.Lock()
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    }

    def authorize(request: Request) -> None:
        supplied = request.headers.get("authorization", "").encode()
        if request.headers.get("origin") != ORIGIN or not secrets.compare_digest(
            supplied, ("Bearer " + ticket).encode()
        ):
            raise HTTPException(403, "Host enrollment authorization required")
        if finished or monotonic() >= deadline:
            raise HTTPException(410, "Enrollment closed")

    @app.get("/")
    async def page() -> HTMLResponse:
        return HTMLResponse(PAGE if decision is None else review.PAGE, headers=headers)

    @app.get("/enroll.js")
    async def script() -> Response:
        return Response(
            SCRIPT if decision is None else review.SCRIPT,
            media_type="text/javascript",
            headers=headers,
        )

    if decision is not None:
        pem = os.getenv("ORBIT_APPROVAL_SIGNING_KEY_PEM")
        signing_key = (
            load_pem_private_key(pem.encode(), password=None)
            if pem is not None
            else None
        )
        if signing_key is not None and not isinstance(signing_key, Ed25519PrivateKey):
            raise ValueError("Operator decision signing requires an Ed25519 key")
        review.add_routes(
            app,
            conninfo,
            decision,
            RP_ID,
            ORIGIN,
            authorize,
            headers,
            signing_key,
            tracer,
        )
        return app

    @app.post("/options")
    async def options(request: Request) -> Response:
        nonlocal challenge
        async with lock:
            authorize(request)
            async with await AsyncConnection.connect(conninfo) as db:
                identity = await (
                    await db.execute("SELECT user_handle FROM orbit_operator_identity")
                ).fetchone()
                if identity is None:
                    raise HTTPException(503, "Operator identity unavailable")
                keys = await (
                    await db.execute("SELECT credential_id FROM orbit_operator_passkey")
                ).fetchall()
            creation = generate_registration_options(
                rp_id=RP_ID,
                rp_name="PersoT",
                user_id=identity[0].bytes,
                user_name="operator",
                exclude_credentials=[
                    PublicKeyCredentialDescriptor(id=row[0]) for row in keys
                ],
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
            )
            challenge = creation.challenge
            return Response(
                options_to_json(creation),
                media_type="application/json",
                headers=headers,
            )

    @app.post("/finish")
    async def finish(request: Request) -> Response:
        nonlocal challenge, finished
        async with lock:
            authorize(request)
            if challenge is None:
                raise HTTPException(409, "Start a registration ceremony")
            expected, challenge = challenge, None
            try:
                verified = verify_registration_response(
                    credential=(await request.body()).decode(),
                    expected_challenge=expected,
                    expected_rp_id=RP_ID,
                    expected_origin=ORIGIN,
                    require_user_verification=True,
                )
            except (WebAuthnException, ValueError, TypeError, KeyError):
                raise HTTPException(400, "Invalid registration response") from None
            async with await AsyncConnection.connect(conninfo) as db:
                row = await (
                    await db.execute(
                        "INSERT INTO orbit_operator_passkey(credential_id,public_key,sign_count) "
                        "VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING credential_id",
                        (
                            verified.credential_id,
                            verified.credential_public_key,
                            verified.sign_count,
                        ),
                    )
                ).fetchone()
                if row is None:
                    raise HTTPException(409, "Credential already registered")
            finished = True
            return Response(status_code=204, headers=headers)

    return app


def main(*, tracer: Tracer | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--review", type=UUID, metavar="DECISION_ID")
    args = parser.parse_args()
    conninfo = os.environ["ORBIT_OPERATOR_DB_DSN"]
    ticket = secrets.token_urlsafe(32)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    config = uvicorn.Config(
        enrollment_app(conninfo, ticket, args.review, tracer=tracer), access_log=False
    )
    with socket.create_server(("127.0.0.1", 8765)) as listener:
        print(
            f"Open this private operator link within five minutes: {ORIGIN}/#{ticket}",
            flush=True,
        )
        asyncio.run(uvicorn.Server(config).serve(sockets=[listener]))


if __name__ == "__main__":
    main()
