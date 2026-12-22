"""Enroll through the operator UI using Chromium's virtual platform authenticator."""

import asyncio
import hashlib
import json
import os
import sys
from uuid import uuid4

from orbit_api.enroll import ORIGIN
from playwright.async_api import Page, async_playwright
from psycopg import AsyncConnection


async def review_action(dsn: str, page: Page, choice: str) -> None:
    decision, task, operation = uuid4(), uuid4(), uuid4()
    document = json.dumps(
        {
            "task": str(task),
            "operation": str(operation),
            "agent": "travel",
            "tool": "hold",
            "input": {"seat": "14C", "price": 400},
        }
    )
    digest = hashlib.sha256(document.encode()).hexdigest()
    async with await AsyncConnection.connect(dsn) as db:
        await db.execute(
            "INSERT INTO orbit_approval(decision_id,task_id,operation_id,action_digest,"
            "expires_at,review_document) VALUES(%s,%s,%s,%s,now()+interval '2 minutes',%s)",
            (decision, task, operation, digest, document),
        )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "orbit_api.enroll",
        "--review",
        str(decision),
        env={**os.environ, "ORBIT_OPERATOR_DB_DSN": dsn},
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
        await page.get_by_role("button", name=choice, exact=True).click()
        await page.get_by_text(
            "Action approved." if choice == "Approve" else "Action rejected."
        ).wait_for(timeout=15000)
        replay = await page.request.post(ORIGIN + "/finish", headers=headers, data={})
        assert replay.status == 409
        async with await AsyncConnection.connect(dsn) as db:
            row = await (
                await db.execute(
                    "SELECT state,operator_credential IS NOT NULL FROM orbit_approval WHERE decision_id=%s",
                    (decision,),
                )
            ).fetchone()
            assert row == ("approved" if choice == "Approve" else "rejected", True)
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
            for choice in ("Approve", "Reject"):
                await review_action(dsn, page, choice)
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
    asyncio.run(verify())
