"""Terminate a gateway worker on either side of a simulated provider commit."""

import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from mcp import Client
from orbit_gateway.approvals import ActionScope, ApprovalProof, sign_approval
from orbit_gateway.ledger import ApprovalLedger
from orbit_gateway.server import (
    Gateway,
    RecoveryDecision,
    RiskTier,
    ToolArguments,
    ToolBinding,
)
from psycopg import AsyncConnection


class Seat(ToolArguments):
    seat: str


async def worker() -> None:
    request = json.loads(sys.stdin.readline())
    scope = ActionScope(UUID(request["task"]), UUID(request["operation"]), "fixture-v1")
    directory = Path(request["directory"])
    provider = directory / "holds.sqlite"

    async def stop_here() -> None:
        print("kill-point", flush=True)
        await asyncio.Event().wait()

    async def hold(args: ToolArguments, action: ActionScope) -> str:
        if request["phase"] in {"before", "retry", "retry_unknown"}:
            await stop_here()
        with sqlite3.connect(provider) as db:
            db.execute(
                "INSERT INTO attempts VALUES (?,?)",
                (str(action.task_id), str(action.operation_id)),
            )
        if request["case"] == "retry_unknown":
            raise TimeoutError
        with sqlite3.connect(provider) as db:
            db.execute(
                "INSERT INTO holds VALUES (?,?,?) ON CONFLICT(task,operation) DO NOTHING",
                (str(action.task_id), str(action.operation_id), "14C"),
            )
        if request["phase"] == "after":
            await stop_here()
        return "14C"

    async def lookup(
        args: ToolArguments, action: ActionScope
    ) -> str | RecoveryDecision | None:
        with sqlite3.connect(provider) as db:
            row = db.execute(
                "SELECT seat FROM holds WHERE task=? AND operation=?",
                (str(action.task_id), str(action.operation_id)),
            ).fetchone()
        if row:
            return str(row[0])
        return (
            RecoveryDecision.RETRY_SAME_KEY
            if request["case"] in {"retry", "retry_unknown"}
            or request["phase"] == "expired"
            else None
        )

    async def read(args: ToolArguments) -> str:
        raise AssertionError("unexpected read handler")

    gateway = Gateway(
        [
            ToolBinding(
                "hold",
                Seat,
                read,
                RiskTier.REVERSIBLE_EXTERNAL,
                write_handler=hold,
                lookup_receipt=lookup,
            )
        ],
        {"travel": frozenset({"hold"})},
        approval_key=Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(request["public"])
        ),
        approval_ledger=ApprovalLedger(os.environ["ORBIT_TEST_DB_DSN"]),
    )
    async with Client(
        gateway.for_agent("travel", scope=scope, proof=ApprovalProof(request["proof"]))
    ) as client:
        result = await client.call_tool("hold", {"seat": "14C"})
        print(result.structured_content["status"], flush=True)


async def scenario(directory: Path, phase: str) -> None:
    directory.mkdir()
    provider = directory / "holds.sqlite"
    with sqlite3.connect(provider) as db:
        db.execute(
            "CREATE TABLE holds(task TEXT, operation TEXT, seat TEXT, PRIMARY KEY(task,operation))"
        )
        db.execute("CREATE TABLE attempts(task TEXT, operation TEXT)")
    key = Ed25519PrivateKey.generate()
    scope = ActionScope(uuid4(), uuid4(), "fixture-v1")
    decision = uuid4()
    args = Seat(seat="14C")
    digest = scope.digest("travel", "hold", 2, args.model_dump(), args)
    async with await AsyncConnection.connect(
        os.environ["ORBIT_TEST_DB_DSN"]
    ) as db_conn:
        await db_conn.execute(
            "INSERT INTO orbit_approval(decision_id,task_id,operation_id,action_digest,expires_at) VALUES (%s,%s,%s,%s,now()+interval '4 minutes')",
            (decision, scope.task_id, scope.operation_id, digest),
        )
        await db_conn.execute(
            "SELECT orbit_settle_approval(%s,%s,true)", (decision, digest)
        )
    request = {
        "case": phase,
        "directory": str(directory),
        "task": str(scope.task_id),
        "operation": str(scope.operation_id),
        "public": key.public_key().public_bytes_raw().hex(),
        "proof": sign_approval(
            key,
            action_digest=digest,
            decision_id=decision,
            expires_at=int(time()) + 240,
        ),
    }
    for step in [phase, "restart", "replay", "expired"]:
        if step == "expired":
            async with await AsyncConnection.connect(
                os.environ["ORBIT_TEST_DB_DSN"]
            ) as db_conn:
                await db_conn.execute(
                    "UPDATE orbit_write_intent SET recorded_at=now()-interval '25 hours' "
                    "WHERE decision_id=%s",
                    (decision,),
                )
                await db_conn.execute(
                    "UPDATE orbit_write_result SET completed_at=now()-interval '25 hours' "
                    "WHERE decision_id=%s",
                    (decision,),
                )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            __file__,
            "worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert process.stdin and process.stdout
            process.stdin.write(json.dumps({**request, "phase": step}).encode() + b"\n")
            await process.stdin.drain()
            process.stdin.close()
            line = (
                (await asyncio.wait_for(process.stdout.readline(), 45)).decode().strip()
            )
            if step == phase:
                assert line == "kill-point", line
                process.kill()
                assert await process.wait() != 0
            else:
                assert line == (
                    "ok"
                    if phase in {"after", "retry"} and step != "expired"
                    else "reconciliation_required"
                ), line
                assert await asyncio.wait_for(process.wait(), 15) == 0
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    with sqlite3.connect(provider) as db:
        assert db.execute("SELECT count(*) FROM holds").fetchone() == (
            int(phase in {"after", "retry"}),
        )
        assert db.execute("SELECT task,operation FROM attempts").fetchall() == (
            [(str(scope.task_id), str(scope.operation_id))] if phase != "before" else []
        )


async def main() -> None:
    with TemporaryDirectory() as root:
        for phase in ("before", "after", "retry", "retry_unknown"):
            await scenario(Path(root) / phase, phase)


if __name__ == "__main__":
    asyncio.run(worker() if sys.argv[1:] == ["worker"] else main())
