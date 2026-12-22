"""Enroll through the operator UI using Chromium's virtual platform authenticator."""

import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx2 import ASGITransport, AsyncClient
from mcp import Client
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from orbit_api.app import create_app, task_trace_context
from orbit_api.enroll import ORIGIN
from orbit_api.enroll import main as operator_main
from orbit_api.resume import ResumeApproval
from orbit_gateway.approvals import ActionScope
from orbit_gateway.ledger import ApprovalLedger
from orbit_gateway.server import Gateway, RiskTier, ToolArguments, ToolBinding
from orbit_schemas import Plan, PlanStep
from orbit_schemas.decisions import UpdatePlan
from orbit_workflows.approval import ApprovalWait
from orbit_workflows.planning import PlannerRequest, PlanningWorkflow
from playwright.async_api import Page, async_playwright
from psycopg import AsyncConnection
from temporalio import activity
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


class SeatHold(ToolArguments):
    seat: str
    price: int


async def review_action(
    dsn: str, page: Page, choice: str, env: WorkflowEnvironment, inventory: Path
) -> None:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    with sqlite3.connect(inventory) as store:
        store.execute(
            "CREATE TABLE holds(task TEXT,operation TEXT,seat TEXT,price INTEGER)"
        )

    async def read(args: ToolArguments) -> str:
        raise AssertionError("Read handler reached for a write")

    async def hold(args: ToolArguments, action: ActionScope) -> str:
        assert isinstance(args, SeatHold)
        with sqlite3.connect(inventory) as store:
            store.execute(
                "INSERT INTO holds VALUES (?,?,?,?)",
                (str(action.task_id), str(action.operation_id), args.seat, args.price),
            )
        return "held-14C"

    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "orbit.gateway.eval"}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    queue = f"travel-plan-{uuid4()}"
    app = create_app(env.client, queue=queue, tracer=provider.get_tracer("orbit.api"))

    @activity.defn(name="orbit.planner.decide.v1")
    async def plan(request: PlannerRequest) -> str:
        return UpdatePlan(
            kind="update_plan",
            plan=Plan(
                steps=[PlanStep(id="hold", agent_type="travel", task=request.task)]
            ),
        ).model_dump_json()

    async with (
        Worker(
            env.client,
            task_queue=queue,
            workflows=[PlanningWorkflow],
            activities=[plan],
        ),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as http,
    ):
        headers = {"Idempotency-Key": str(uuid4())}
        body = {
            "text": "Hold seat 14C",
            "acceptance_criteria": ["Verify the seat hold"],
        }
        first = await http.post("/v1/tasks", headers=headers, json=body)
        assert first.status_code == 202
        task_id = UUID(first.json()["id"])
        parent = await task_trace_context(env.client, task_id)
        assert parent is not None
        again = await http.post("/v1/tasks", headers=headers, json=body)
        assert again.status_code == 202 and again.json() == first.json()
        await asyncio.wait_for(
            env.client.get_workflow_handle(str(task_id)).result(), 30
        )
        status = await http.get(first.headers["Location"])
        assert (
            status.json()["planning_result"]["plan"]["steps"][0]["agent_type"]
            == "travel"
        )
    scope = ActionScope(task_id, uuid4(), "travel-v1")
    gateway = Gateway(
        [
            ToolBinding(
                "hold", SeatHold, read, RiskTier.REVERSIBLE_EXTERNAL, write_handler=hold
            )
        ],
        {"travel": frozenset({"hold"})},
        approval_key=key.public_key(),
        approval_ledger=ApprovalLedger(dsn),
        tracer=provider.get_tracer("orbit.gateway"),
    )
    args = SeatHold(seat="14C", price=400)
    document = scope.review_document("travel", "hold", 2, args.model_dump(), args)
    restored = await task_trace_context(env.client, task_id)
    async with Client(
        gateway.for_agent("travel", scope=scope, parent_context=restored)
    ) as client:
        initial = await client.call_tool("hold", args.model_dump())
        assert initial.structured_content["status"] == "approval_required"
        decision = UUID(initial.structured_content["decision_id"])
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        __file__,
        "--review",
        str(decision),
        env={
            **os.environ,
            "ORBIT_OPERATOR_DB_DSN": dsn,
            "ORBIT_APPROVAL_SIGNING_KEY_PEM": pem,
        },
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert proc.stdout
        url = (
            (await asyncio.wait_for(proc.stdout.readline(), 15))
            .decode()
            .strip()
            .split()[-1]
        )
        await page.goto("about:blank")
        await page.goto(url)
        await page.get_by_text(document, exact=True).wait_for(timeout=10000)
        headers = {"Origin": ORIGIN, "Authorization": "Bearer " + url.split("#")[1]}
        changed = await page.request.post(
            ORIGIN + "/options/approve", headers=headers, data={"digest": "wrong"}
        )
        assert changed.status == 409
        challenge = await page.request.post(
            ORIGIN + "/options/approve",
            headers=headers,
            data={"digest": initial.structured_content["action_digest"]},
        )
        assert challenge.status == 200
        invalid = await page.request.post(ORIGIN + "/finish", headers=headers, data={})
        assert invalid.status == 403
        failed = json.loads(await asyncio.wait_for(proc.stdout.readline(), 10))
        assert failed["name"] == "orbit.operator.settle", failed["name"]
        assert failed["attributes"] == {
            "orbit.decision_id": str(decision),
            "orbit.outcome": "unsettled",
        }, sorted(failed["attributes"])
        assert not failed["events"]
        resume = ResumeApproval(dsn, gateway, scope.configuration_revision)
        async with Worker(
            env.client,
            task_queue=str(decision),
            workflows=[ApprovalWait],
            activities=[resume.resume],
        ):
            waiting = await env.client.start_workflow(
                ApprovalWait.run,
                str(decision),
                id=f"review-{decision}",
                task_queue=str(decision),
            )
            await page.get_by_role("button", name=choice, exact=True).click()
            await page.get_by_text(
                "Action approved." if choice == "Approve" else "Action rejected."
            ).wait_for(timeout=15000)
            assert await asyncio.wait_for(waiting.result(), 30) == (
                "ok" if choice == "Approve" else "rejected"
            )
        replay = await page.request.post(ORIGIN + "/finish", headers=headers, data={})
        assert replay.status == 409
        async with await AsyncConnection.connect(dsn) as db:
            row = await (
                await db.execute(
                    "SELECT state,operator_credential IS NOT NULL FROM orbit_approval WHERE decision_id=%s",
                    (decision,),
                )
            ).fetchone()
            assert row == ("claimed" if choice == "Approve" else "rejected", True)
        async with Client(
            gateway.for_agent("travel", scope=scope, parent_context=restored)
        ) as client:
            changed_call = await client.call_tool("hold", {"seat": "14C", "price": 401})
            assert changed_call.structured_content["status"] == "approval_required"
            for _ in range(2):
                resumed = await client.call_tool("hold", args.model_dump())
                if choice == "Approve":
                    assert resumed.structured_content == {"status": "ok"}
                    assert resumed.content[0].model_dump()["text"] == "held-14C"
                else:
                    assert resumed.structured_content["review_state"] == "rejected"
        with provider.get_tracer("orbit.eval").start_as_current_span(
            "orbit.provider.verify",
            context=restored,
            record_exception=False,
            set_status_on_exception=False,
            attributes={
                "orbit.task_id": str(scope.task_id),
                "orbit.operation_id": str(scope.operation_id),
            },
        ) as verification:
            with sqlite3.connect(inventory) as store:
                holds = store.execute(
                    "SELECT task,operation,seat,price FROM holds"
                ).fetchall()
            assert holds == (
                [(str(scope.task_id), str(scope.operation_id), "14C", 400)]
                if choice == "Approve"
                else []
            )
            verification.set_attribute(
                "orbit.outcome", "one_hold" if holds else "no_hold"
            )
        spans = exporter.get_finished_spans()
        intake, retry, initial_span = spans[:3]
        assert intake.name == retry.name == "orbit.task.submit"
        assert intake.attributes and intake.attributes["orbit.outcome"] == "accepted"
        assert retry.attributes and retry.attributes["orbit.outcome"] == "replayed"
        assert initial_span.parent and intake.context
        assert (
            len(retry.links) == 1
            and retry.links[0].context.span_id == intake.context.span_id
        )
        assert initial_span.parent.span_id == intake.context.span_id
        assert initial_span.context and initial_span.attributes
        settlement = json.loads(await asyncio.wait_for(proc.stdout.readline(), 10))
        assert settlement["name"] == "orbit.operator.settle"
        assert settlement["parent_id"] == f"0x{initial_span.context.span_id:016x}"
        assert (
            settlement["context"]["trace_id"]
            == f"0x{initial_span.context.trace_id:032x}"
        )
        assert settlement["attributes"] == {
            "orbit.decision_id": str(decision),
            "orbit.outcome": "approved" if choice == "Approve" else "rejected",
        }
        assert [
            (event["name"], event["attributes"]) for event in settlement["events"]
        ] == [("decision.committed", {})]
        assert initial_span.attributes["orbit.decision_id"] == str(decision)
        dispatched = [
            s for s in spans if any(e.name == "write.dispatch" for e in s.events)
        ]
        if choice == "Approve":
            assert len(dispatched) == 1
            executed = dispatched[0]
            assert executed.parent and executed.context
            assert (
                f"0x{executed.parent.span_id:016x}" == settlement["context"]["span_id"]
            )
            assert executed.context.trace_id == initial_span.context.trace_id
            assert [e.name for e in executed.events] == [
                "grant.allowed",
                "approval.verified",
                "write.dispatch",
                "receipt.committed",
            ]
            assert (
                sum(any(e.name == "receipt.available" for e in s.events) for s in spans)
                == 2
            )
        else:
            assert not dispatched
        for span in spans:
            assert span.attributes and set(span.attributes) <= {
                "orbit.task_id",
                "orbit.operation_id",
                "orbit.agent",
                "orbit.tool",
                "orbit.outcome",
                "orbit.decision_id",
                "orbit.risk_tier",
            }
            assert span.attributes["orbit.task_id"] == str(scope.task_id)
            for secret in ("14C", "held-14C", "PRIVATE KEY", "operator_proof"):
                assert secret not in span.to_json()
        if output := os.getenv("ORBIT_EVAL_TRACE_DIR"):
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{choice.lower()}.json").write_text(
                json.dumps(
                    sorted(
                        [failed, settlement, *(json.loads(s.to_json()) for s in spans)],
                        key=lambda s: s["start_time"],
                    ),
                    indent=2,
                ),
                encoding="utf-8",
            )
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


async def verify() -> None:
    dsn = os.environ["ORBIT_TEST_DB_DSN"]
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "orbit_api.enroll",
        env={**os.environ, "ORBIT_OPERATOR_DB_DSN": dsn},
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        line = await asyncio.wait_for(process.stdout.readline(), 15)
        url = line.decode().strip().split()[-1]
        assert url.startswith(ORIGIN + "/#")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chrome")
            page = await browser.new_page()
            cdp = await page.context.new_cdp_session(page)
            await cdp.send("WebAuthn.enable")
            await cdp.send(
                "WebAuthn.addVirtualAuthenticator",
                {
                    "options": {
                        "protocol": "ctap2",
                        "transport": "internal",
                        "hasResidentKey": True,
                        "hasUserVerification": True,
                        "isUserVerified": True,
                        "automaticPresenceSimulation": True,
                    }
                },
            )
            await page.goto(url)
            denied = await page.request.post(
                ORIGIN + "/options", headers={"Origin": ORIGIN}
            )
            assert denied.status == 403
            await page.get_by_role("button", name="Create passkey").click()
            await page.get_by_text(
                "Passkey enrolled. You can close this page."
            ).wait_for(timeout=15000)
            closed = await page.request.post(
                ORIGIN + "/options",
                headers={
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + url.split("#")[1],
                },
            )
            assert closed.status == 410
            process.terminate()
            await process.wait()
            async with await WorkflowEnvironment.start_local(
                data_converter=pydantic_data_converter
            ) as env:
                with TemporaryDirectory() as directory:
                    for choice in ("Approve", "Reject"):
                        await review_action(
                            dsn, page, choice, env, Path(directory) / f"{choice}.sqlite"
                        )
            await browser.close()
        async with await AsyncConnection.connect(dsn) as db:
            row = await (
                await db.execute(
                    "SELECT count(*) FROM orbit_operator_passkey WHERE "
                    "octet_length(public_key)>0 AND revoked_at IS NULL"
                )
            ).fetchone()
            assert row == (1,)
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()


if __name__ == "__main__":
    if "--review" in sys.argv:
        operator_provider = TracerProvider(
            resource=Resource({"service.name": "orbit.operator.eval"})
        )
        operator_provider.add_span_processor(
            SimpleSpanProcessor(
                ConsoleSpanExporter(
                    formatter=lambda span: span.to_json(indent=None) + "\n"
                )
            )
        )
        operator_main(tracer=operator_provider.get_tracer("orbit.operator"))
    else:
        asyncio.run(verify())
