"""Enroll through the operator UI using Chromium's virtual platform authenticator."""

import asyncio
import os
import sys

from orbit_api.enroll import ORIGIN
from playwright.async_api import async_playwright
from psycopg import AsyncConnection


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
