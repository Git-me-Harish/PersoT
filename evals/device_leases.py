"""Race independent Valkey clients and fence stale calls at the device executor."""

import asyncio
import os
from uuid import uuid4

from orbit_kernel.leases import DeviceInput, DeviceLeases
from redis.asyncio import Redis


async def verify() -> None:
    resource = uuid4()
    url = os.getenv("ORBIT_TEST_VALKEY_URL", "redis://127.0.0.1:6379/0")
    async with Redis.from_url(url) as first, Redis.from_url(url) as second:
        a, b = DeviceLeases(first), DeviceLeases(second)
        results = await asyncio.gather(
            *(
                client.acquire(resource, uuid4(), "background", 5000)
                for client in [a, b] * 10
            )
        )
        winners = [lease for lease in results if lease is not None]
        assert len(winners) == 1
        old = winners[0]
        assert await b.acquire(resource, old.owner, "background", 5000) == old
        assert await b.renew(old, 10000)
        device = DeviceInput(resource, b)
        started, finish = asyncio.Event(), asyncio.Event()
        events: list[str] = []

        async def running() -> None:
            events.append("started")
            started.set()
            await finish.wait()
            events.append("finished")

        async def next_input() -> None:
            events.append("next")

        running_task = asyncio.create_task(device.dispatch(old, running))
        await started.wait()
        stale_task = asyncio.create_task(device.dispatch(old, next_input))
        urgent = await b.acquire(resource, uuid4(), "interactive", 10000)
        assert urgent and urgent.token > old.token
        assert not await a.renew(old, 10000) and not await a.release(old)
        assert await a.acquire(resource, uuid4(), "interactive", 10000) is None
        new_task = asyncio.create_task(device.dispatch(urgent, next_input))
        finish.set()
        await running_task
        try:
            await stale_task
        except PermissionError:
            pass
        else:
            raise AssertionError("Superseded command reached the executor")
        await new_task
        assert events == ["started", "finished", "next"]
        assert await a.release(urgent)
        expired = await b.acquire(resource, old.owner, "background", 30)
        assert expired
        async with asyncio.timeout(3):
            while await a.valid(expired):
                await asyncio.sleep(0.01)
        entered = asyncio.Event()

        async def holder() -> None:
            async with a.hold(resource, "background", 10000) as current:
                assert current.token > expired.token and not await b.release(expired)
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(holder())
        await entered.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        async with b.hold(resource, "background", 10000) as replacement:
            assert await a.valid(replacement)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(), 30))
