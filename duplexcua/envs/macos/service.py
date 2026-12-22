"""Versioned guest requests over a single pinned SSH session. Never retry a mutation."""
from __future__ import annotations

import asyncio
import hashlib
import json

from duplexcua.api import EnvironmentFailure

from .catalog import TOOLS


API = "1.0"
LIMIT = 16 * 1024**2
MAX_STATE_BYTES = 256 * 1024**2
COMMAND = "/opt/homebrew/Caskroom/miniconda/base/envs/server/bin/python3 -I -B /opt/duplexcua/service.pyz"


class GuestError(EnvironmentFailure):
    """The guest service failed or cannot be trusted for this trial."""


class GuestMismatch(RuntimeError):
    """An incompatible deployment cannot be corrected by retrying one item."""


async def check_guest(provider, digest):
    """Probe only a disposable clone. A launch check deliberately exercises its application guard."""
    client = GuestClient(provider, digest)
    try:
        await provider.boot()
        info = await client.connect()
        guest = info["guest"]
        if not all(guest.get(key) is True for key in ("pyobjc", "accessibility", "eslogger")):
            raise GuestError("guest requires PyObjC, accessibility permission and eslogger access")
        await client.request("session.open", profile="ax", allow_commands=False, deny=[])
        observation = await client.request("tool.call", name="observe", arguments={}, call_id="probe")
        if not observation.get("ok"):
            raise GuestError("guest accessibility probe failed")
        check = await client.request("audit.check", timeout=150)
        if not check.get("passed") or not check.get("terminated"):
            raise GuestError("guest guard probe failed")
        return dict(guest, detector=check["detector"])
    finally:
        try:
            await client.close()
        finally:
            await provider.close()


class GuestClient:
    def __init__(self, provider, digest: str):
        self.provider, self.digest = provider, digest
        self.process = None
        self.lock = asyncio.Lock()
        self.sequence = 0
        self.failed = False

    async def connect(self):
        if self.process:
            raise GuestError("already connected")
        self.process = await asyncio.create_subprocess_exec(
            *self.provider.ssh(), COMMAND, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=LIMIT)
        try:
            info = await self.request("hello")
            if (info["api"] != API or info["service_digest"] != self.digest
                    or info["observation_format"] != "ax4/2" or info["tools"] != TOOLS
                    or info["allow_commands"] is not False):
                raise GuestMismatch("guest service or tool catalog mismatch")
            return info
        except BaseException:
            await self.close()
            raise

    async def request(self, method, *, timeout=60, **params):
        async with self.lock:
            if self.failed or not self.process:
                raise GuestError("guest connection unavailable")
            self.sequence += 1
            payload = json.dumps(dict(api=API, method=method, seq=self.sequence, params=params),
                                 ensure_ascii=False, allow_nan=False).encode() + b"\n"
            if len(payload) > LIMIT:
                raise GuestError("guest request too large")
            # A cancelled poll or tool still owns one reply. Drain it before another
            # request (notably the final health check) can acquire the channel.
            exchange = asyncio.create_task(self._exchange(payload, method, timeout))
            try:
                return await asyncio.shield(exchange)
            except asyncio.CancelledError:
                await asyncio.gather(exchange, return_exceptions=True)
                raise

    async def _exchange(self, payload, method, timeout):
        try:
            async with asyncio.timeout(timeout):
                self.process.stdin.write(payload)
                await self.process.stdin.drain()
                line = await self.process.stdout.readline()
                if not line.endswith(b"\n") or len(line) > LIMIT:
                    raise GuestError("incomplete guest reply")
                reply = json.loads(line)
                if "bytes" in reply:
                    size = reply["bytes"]
                    if (reply["api"] != API or reply["seq"] != self.sequence or type(size) is not int
                            or not LIMIT <= size <= MAX_STATE_BYTES):
                        raise GuestError("invalid guest reply header")
                    raw = await self.process.stdout.readexactly(size)
                    if (await self.process.stdout.readexactly(1) != b"\n"
                            or hashlib.sha256(raw).hexdigest() != reply["sha256"]):
                        raise GuestError("guest reply digest or boundary mismatch")
                    reply = json.loads(raw)
                if reply["api"] != API or reply["seq"] != self.sequence or "error" in reply:
                    raise GuestError(f"guest rejected {method} or sent an unexpected reply")
                return reply["result"]
        except (OSError, EOFError, KeyError, ValueError, TypeError) as exc:
            self.failed = True
            raise GuestError(f"{method} failed ({type(exc).__name__})") from exc
        except BaseException:
            self.failed = True
            raise

    async def close(self):
        process, self.process = self.process, None
        if process:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except asyncio.TimeoutError:
                if process.returncode is None:
                    process.kill()
                await process.wait()
