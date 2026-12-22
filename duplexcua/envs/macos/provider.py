"""A cold Lume clone per attempt. Recover interrupted owners under exclusive slot leases."""
from __future__ import annotations

import asyncio
import copy
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

from duplexcua.api import EnvironmentFailure


LEASE_POLL_S = 5
STARTUP_ATTEMPTS = 2


class SlotBusy(RuntimeError):
    """Another batch is using every local VM slot."""


class HostUnavailable(RuntimeError):
    """The host cannot supply a trusted clone. Leave the item pending for resume."""


class SeedUnavailable(HostUnavailable):
    """The configured VM software or stopped seed is unavailable."""


def lease_ip(text: str, mac: str, now: float) -> str | None:
    """Ignore expired leases and addresses that have since gone to a different machine."""
    newest = {}
    for block in re.findall(r"\{([^{}]*)\}", text):
        row = dict(line.strip().split("=", 1) for line in block.splitlines() if "=" in line)
        if not {"ip_address", "hw_address", "lease"} <= row.keys():
            continue
        ip = str(ipaddress.IPv4Address(row["ip_address"]))
        expires = int(row["lease"], 0)
        if ip not in newest or expires > newest[ip][0]:
            newest[ip] = expires, row["hw_address"].lower()
    target = "1," + ":".join(format(int(part, 16), "x") for part in mac.split(":"))
    matches = [(until, ip) for ip, (until, address) in newest.items() if address == target and until > now]
    return max(matches)[1] if matches else None


class LumeProvider:
    """Use a private SSH identity and a pinned guest host key installed when importing the seed."""

    def __init__(self, *, seed: str, identity: Path, known_hosts: Path, host_alias: str,
                 storage: Path = Path.home() / ".lume", lume: str = "lume", memory_mib: int = 6144,
                 display: str = "2662x1664", slots: int = 2):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", seed) or slots not in (1, 2):
            raise ValueError("invalid seed or slot count")
        self.seed, self.storage, self.lume = seed, storage.resolve(), lume
        self.identity, self.known_hosts, self.host_alias = identity, known_hosts, host_alias
        self.memory_mib, self.display, self.slots = memory_mib, display, slots
        self.name = "duplexcua-trial-" + secrets.token_hex(10)
        self.mac = "02:" + secrets.token_bytes(5).hex(":")
        self._owned = self._slot = self.ip = None
        self._journal: Path | None = None

    def _disk(self, vm):
        path = self.storage / vm / "disk.img"
        if path.resolve() != path or not path.is_file():
            raise RuntimeError("missing or linked VM disk")
        stat = path.stat()
        return stat.st_dev, stat.st_ino

    def _verify(self):
        if (self._owned is None or self.name == self.seed or self._disk(self.name) != self._owned
                or self._owned == self._disk(self.seed)):
            raise RuntimeError("refusing to touch an unowned VM")

    def _register(self) -> None:
        """Publish the reserved name before cloning, then bind it to the new disk."""
        record = dict(name=self.name, storage=str(self.storage), seed=self.seed, disk=self._owned)
        temporary = self._journal.with_suffix(".tmp-" + secrets.token_hex(8))
        with temporary.open("x") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self._journal)

    def _recover(self, journal: Path) -> None:
        """Under the slot lock, reap only a registered clone with the recorded disk identity."""
        if not os.path.lexists(journal):
            return
        if journal.is_symlink() or not journal.is_file():
            raise HostUnavailable("unsafe Lume ownership record")
        record = json.loads(journal.read_bytes())
        name = record["name"]
        if (record["storage"] != str(self.storage) or record["seed"] != self.seed
                or not re.fullmatch(r"duplexcua-trial-[0-9a-f]{20}", name) or name == self.seed):
            raise HostUnavailable("unexpected Lume ownership record")
        if not os.path.lexists(self.storage / name):
            journal.unlink()
            return
        if not record["disk"] or tuple(record["disk"]) != self._disk(name):
            raise HostUnavailable(f"verify the orphaned clone {name} manually before reusing its slot")
        previous = copy.copy(self)
        previous._slot = None  # the caller keeps the lock throughout recovery
        previous.name, previous._owned = name, tuple(record["disk"])
        previous._remove_owned()
        journal.unlink()

    def recover(self) -> None:
        """Check every idle slot before the doctor probe, without disturbing active owners."""
        self._lease(sweep=True)

    def _lease(self, *, sweep: bool = False) -> None:
        locks = self.storage.parent / ".duplexcua-slots"
        locks.mkdir(mode=0o700, exist_ok=True)
        if locks.is_symlink() or locks.stat().st_uid != os.getuid() or locks.stat().st_mode & 0o022:
            raise HostUnavailable("unsafe Lume slot directory")
        for i in range(self.slots):
            stream = (locks / f"{i}.lock").open("a")
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                stream.close()
                continue
            journal = locks / f"{i}.json"
            try:
                self._recover(journal)
            except BaseException:
                stream.close()
                raise
            if sweep:
                stream.close()
                continue
            self._slot, self._journal = stream, journal
            return
        if sweep:
            return
        raise SlotBusy("all configured Lume slots are busy")

    def _run(self, *args, timeout=60):
        if args[0] == "clone":
            args = (*args, "--source-storage", self.storage, "--dest-storage", self.storage)
        elif args[0] != "--version":
            args = (*args, "--storage", self.storage)
        result = subprocess.run([self.lume, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"Lume {args[0]} failed (exit {result.returncode})")
        return result.stdout.strip()

    def _info(self, name):
        raw = self._run("get", name, "--format", "json")
        row, = json.loads(raw[raw.index("["):])
        if row["name"] != name or row["locationName"] != str(self.storage):
            raise RuntimeError("unexpected VM identity or storage")
        return row

    def ssh(self, ip=None):
        target = str(ipaddress.IPv4Address(ip or self.ip))
        return ["ssh", "-F", "/dev/null", "-i", str(self.identity), "-o", "BatchMode=yes",
                "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5",
                "-o", "HostKeyAlias=" + self.host_alias, "-o", "UserKnownHostsFile=" + str(self.known_hosts),
                "admin@" + target]

    def _wait_ready(self):
        deadline = time.monotonic() + 480
        leases = Path("/var/db/dhcpd_leases")
        while time.monotonic() < deadline:
            ip = lease_ip(leases.read_text() if leases.exists() else "", self.mac, time.time())
            if ip:
                try:
                    result = subprocess.run([*self.ssh(ip), "stat -f%Su /dev/console; /sbin/ifconfig -a"],
                                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
                except subprocess.TimeoutExpired:
                    continue
                if (result.returncode == 0 and result.stdout.split()[:1] == ["admin"]
                        and f"ether {self.mac}" in result.stdout):
                    self.ip = ip
                    return
            time.sleep(2)
        raise TimeoutError("guest did not reach the expected console user and MAC address")

    def _boot(self):
        if self._slot or self._owned:
            raise RuntimeError("trial already owns a slot")
        self._lease()
        try:
            try:
                version = self._run("--version")
                seed = self._info(self.seed)
                self._disk(self.seed)
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
                raise SeedUnavailable("cannot inspect the configured seed") from exc
            if version != "0.9.0":
                raise SeedUnavailable("expected Lume 0.9.0")
            if seed["status"] != "stopped" or seed.get("savedState") or not seed.get("machineIdentifier"):
                raise SeedUnavailable("expected a cold stopped seed")
            if os.path.lexists(self.storage / self.name):
                raise RuntimeError("clone path already exists")
            self._register()
            try:
                self._run("clone", self.seed, self.name, timeout=600)
            finally:
                # A timed-out Lume process can already have created the private disk.
                if os.path.lexists(self.storage / self.name / "disk.img"):
                    self._owned = self._disk(self.name)
                    self._verify()
                    self._register()
            self._verify()
            self._run("set", self.name, "--mac-address", self.mac, "--memory", f"{self.memory_mib}MB",
                      "--machine-identifier", seed["machineIdentifier"], "--display", self.display)
            cfg = self._info(self.name)
            if (cfg["macAddress"].lower() != self.mac or cfg["memorySize"] != self.memory_mib * 1024**2
                    or cfg["display"] != self.display or cfg["machineIdentifier"] != seed["machineIdentifier"]):
                raise RuntimeError("clone settings mismatch")
            self._verify()
            self._run("run", self.name, "--display", "none", "--vnc", "disabled", "--detach",
                      "--network", "nat", "--no-clipboard-device")
            self._wait_ready()
            live = self._info(self.name)
            if (live["status"] != "running" or live.get("vncUrl") or live.get("sharedDirectories")
                    or live.get("networkMode") != "nat"):
                raise RuntimeError("unexpected guest state, sharing or network")
        except BaseException:
            self._cleanup()
            raise

    def _remove_owned(self) -> None:
        self._verify()
        if self._info(self.name)["status"] != "stopped":
            try:
                self._run("stop", self.name)
            except (RuntimeError, subprocess.TimeoutExpired):
                self._verify()
                self._run("stop", self.name, "--force")
        self._verify()
        self._run("delete", self.name, "--force", timeout=120)
        if os.path.lexists(self.storage / self.name):
            raise RuntimeError("clone directory still exists")
        self._owned = self.ip = None

    def _cleanup(self) -> None:
        if self._slot is None:
            return
        try:
            if self._owned is not None:
                self._remove_owned()
            if not os.path.lexists(self.storage / self.name):
                self._journal.unlink(missing_ok=True)
        finally:
            # A failed deletion transfers responsibility to the next holder of this slot.
            self._slot.close()
            self._slot = self._owned = self._journal = self.ip = None

    async def boot(self) -> None:
        """Wait for a slot without spending trial attempts. Stop the batch on repeated host failure."""
        failures = 0
        while True:
            boot = asyncio.create_task(asyncio.to_thread(self._boot))
            try:
                await asyncio.shield(boot)
                return
            except SlotBusy:
                await asyncio.sleep(LEASE_POLL_S)
            except HostUnavailable:
                raise
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                failures += 1
                if failures >= STARTUP_ATTEMPTS:
                    raise HostUnavailable(f"clone startup failed twice ({type(exc).__name__})") from exc
                await asyncio.sleep(LEASE_POLL_S)
            except asyncio.CancelledError:
                try:
                    await asyncio.gather(boot, return_exceptions=True)
                finally:
                    await self.close()
                raise

    async def close(self):
        try:
            await asyncio.shield(asyncio.to_thread(self._cleanup))
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            raise EnvironmentFailure(f"clone cleanup failed ({type(exc).__name__})") from exc
