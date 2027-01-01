"""Valkey leases and serialized input admission for one device or browser profile."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal, TypeVar
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.commands.core import AsyncScript

Priority = Literal["background", "interactive"]
T = TypeVar("T")

_ACQUIRE = """
local owner = redis.call('HGET', KEYS[1], 'owner')
if owner then
    local priority = redis.call('HGET', KEYS[1], 'priority')
    if owner == ARGV[1] and priority == ARGV[2] then
        return redis.call('HGET', KEYS[1], 'token')
    end
    if priority ~= 'background' or ARGV[2] ~= 'interactive' then return false end
end
redis.call('INCR', KEYS[2])
local token = redis.call('GET', KEYS[2])
redis.call('HSET', KEYS[1], 'owner', ARGV[1], 'priority', ARGV[2], 'token', token)
redis.call('PEXPIRE', KEYS[1], ARGV[3])
return token
"""

_IF_CURRENT = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] or
   redis.call('HGET', KEYS[1], 'token') ~= ARGV[2] then return 0 end
"""


@dataclass(frozen=True)
class DeviceLease:
    resource: UUID
    owner: UUID
    token: int


class DeviceLeases:
    def __init__(self, client: Redis) -> None:
        self._acquire = client.register_script(_ACQUIRE)
        self._renew = client.register_script(
            _IF_CURRENT + "return redis.call('PEXPIRE', KEYS[1], ARGV[3])"
        )
        self._release = client.register_script(
            _IF_CURRENT + "return redis.call('DEL', KEYS[1])"
        )
        self._valid = client.register_script(_IF_CURRENT + "return 1")

    @staticmethod
    def _key(resource: UUID) -> str:
        return f"orbit:device:{{{resource}}}"

    @staticmethod
    def _ttl(ttl_ms: int) -> int:
        if type(ttl_ms) is not int or not 1 <= ttl_ms <= 86400000:
            raise ValueError("Lease duration must be between 1 ms and one day")
        return ttl_ms

    async def acquire(
        self, resource: UUID, owner: UUID, priority: Priority, ttl_ms: int
    ) -> DeviceLease | None:
        if priority not in ("interactive", "background"):
            raise ValueError("Unknown device priority")
        key = self._key(resource)
        token = await self._acquire(
            keys=[key, key + ":sequence"],
            args=[str(owner), priority, self._ttl(ttl_ms)],
        )
        return DeviceLease(resource, owner, int(token)) if token is not None else None

    async def _current(
        self, lease: DeviceLease, action: AsyncScript, *args: int
    ) -> bool:
        return bool(
            await action(
                keys=[self._key(lease.resource)],
                args=[str(lease.owner), str(lease.token), *args],
            )
        )

    async def renew(self, lease: DeviceLease, ttl_ms: int) -> bool:
        return await self._current(lease, self._renew, self._ttl(ttl_ms))

    async def release(self, lease: DeviceLease) -> bool:
        return await self._current(lease, self._release)

    async def valid(self, lease: DeviceLease) -> bool:
        return await self._current(lease, self._valid)

    @asynccontextmanager
    async def hold(
        self, resource: UUID, priority: Priority, ttl_ms: int
    ) -> AsyncIterator[DeviceLease]:
        lease = await self.acquire(resource, uuid4(), priority, ttl_ms)
        if lease is None:
            raise BlockingIOError("Device lease already held")
        try:
            yield lease
        finally:
            await self.release(lease)


class DeviceInput:
    """One instance per physical resource at its sole input executor."""

    def __init__(self, resource: UUID, leases: DeviceLeases) -> None:
        self.resource = resource
        self.leases = leases
        self._lock = asyncio.Lock()

    async def dispatch(
        self, lease: DeviceLease, action: Callable[[], Awaitable[T]]
    ) -> T:
        async with self._lock:
            if lease.resource != self.resource or not await self.leases.valid(lease):
                raise PermissionError("Device lease is no longer current")
            return await action()
