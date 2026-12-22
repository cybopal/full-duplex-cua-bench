"""Offline clone ownership and lease tests. No system Lume calls."""
import asyncio
import os
import threading

import pytest

from duplexcua.envs.macos.provider import LumeProvider, lease_ip


def test_leases():
    def lease(ip, mac, expires):
        return f"{{\nip_address=192.0.2.{ip}\nhw_address=1,{mac}\nlease={expires:#x}\n}}\n"
    mac = "02:04:06:08:0a:00"
    leases = lease(1, "2:4:6:8:a:0", 10) + lease(2, "2:4:6:8:a:0", 30)
    assert lease_ip(leases, mac, 11) == "192.0.2.2"
    assert lease_ip(leases, mac, 30) is None
    assert lease_ip(leases + lease(2, "2:4:6:8:a:1", 45), mac, 11) is None


class FakeLume(LumeProvider):
    def __init__(self, tmp_path):
        super().__init__(storage=tmp_path / "storage", seed="seed", slots=1, identity=tmp_path / "key",
                         known_hosts=tmp_path / "known_hosts", host_alias="guest")
        seed = self.storage / self.seed
        seed.mkdir(exist_ok=True, parents=True)
        (seed / "disk.img").touch()
        self.calls = []
        self.running = False

    def _info(self, name):
        return dict(status="running" if self.running and name != self.seed else "stopped",
                    machineIdentifier="id", networkMode="nat", display=self.display,
                    macAddress=self.mac, memorySize=self.memory_mib * 1024**2)

    def _wait_ready(self):
        self.ip = "192.0.2.1"

    def _run(self, command, *args, **kwargs):
        self.calls.append(command)
        if command == "--version":
            return "0.9.0"
        clone = self.storage / self.name
        if command == "clone":
            assert args == (self.seed, self.name)
            clone.mkdir()
            (clone / "disk.img").touch()
        else:
            assert args[0] == self.name != self.seed
            if command in ("run", "stop"):
                self.running = command == "run"
            if command == "delete":
                assert not self.running
                (clone / "disk.img").unlink()
                clone.rmdir()


def test_slot_held_until_cleanup(tmp_path):
    first, second = FakeLume(tmp_path), FakeLume(tmp_path)
    first._boot()
    assert "StrictHostKeyChecking=yes" in first.ssh()
    with pytest.raises(RuntimeError, match="busy"):
        second._boot()
    first._cleanup()
    first._cleanup()
    second._boot()
    second._cleanup()
    for provider in (first, second):
        assert provider.calls == ["--version", "clone", "set", "run", "stop", "delete"]


def test_boot_error_releases_owned_clone(tmp_path, monkeypatch):
    vm = FakeLume(tmp_path)
    def fail():
        raise TimeoutError
    monkeypatch.setattr(vm, "_wait_ready", fail)
    with pytest.raises(TimeoutError):
        vm._boot()
    assert vm.calls[-2:] == ["stop", "delete"]
    assert not (vm.storage / vm.name).exists()


@pytest.mark.parametrize("replacement", ["other", "seed", "symlink"])
def test_disk_replacement_refuses_stop_and_delete(tmp_path, replacement):
    vm = FakeLume(tmp_path)
    vm._boot()
    disk = vm.storage / vm.name / "disk.img"
    disk.rename(disk.with_name("original"))
    source = vm.storage / vm.seed / "disk.img"
    if replacement == "seed":
        os.link(source, disk)
    elif replacement == "symlink":
        disk.symlink_to(source)
    else:
        disk.touch()
    with pytest.raises(RuntimeError):
        vm._cleanup()
    assert vm.calls[-1] == "run"
    assert source.exists()


def test_boot_cancel_joins_worker_before_cleanup(tmp_path, monkeypatch):
    vm = FakeLume(tmp_path)
    arrived, release = threading.Event(), threading.Event()
    def wait():
        arrived.set()
        assert release.wait(5)
    monkeypatch.setattr(vm, "_wait_ready", wait)

    async def run():
        task = asyncio.create_task(vm.boot())
        assert await asyncio.to_thread(arrived.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert vm.calls[-2:] == ["stop", "delete"]


def test_clone_timeout_after_disk_creation_cleans_registered_disk(tmp_path, monkeypatch):
    vm = FakeLume(tmp_path)
    run = vm._run

    def timeout(command, *args, **kwargs):
        result = run(command, *args, **kwargs)
        if command == "clone":
            assert vm.name in vm._journal.read_text()
            raise TimeoutError("clone")
        return result

    monkeypatch.setattr(vm, "_run", timeout)
    with pytest.raises(TimeoutError):
        vm._boot()
    assert vm.calls[-1] == "delete" and not (vm.storage / vm.name).exists()


def test_failed_delete_is_retried_under_the_next_lease(tmp_path, monkeypatch):
    vm = FakeLume(tmp_path)
    vm._boot()
    old, journal = vm.storage / vm.name, vm._journal
    run = vm._run

    def failed(command, *args, **kwargs):
        if command == "delete":
            raise RuntimeError("busy disk")
        return run(command, *args, **kwargs)

    monkeypatch.setattr(vm, "_run", failed)
    with pytest.raises(RuntimeError, match="busy disk"):
        vm._cleanup()
    assert old.exists() and journal.exists()
    unrelated = vm.storage / ("duplexcua-trial-" + "f" * 20)
    unrelated.mkdir()
    second = FakeLume(tmp_path)
    second._boot()
    assert not old.exists() and unrelated.exists()
    assert second.calls[0] == "delete"
    second._cleanup()
    assert not journal.exists()


def test_stale_record_does_not_authorize_replacement_disk(tmp_path):
    from duplexcua.envs.macos.provider import HostUnavailable

    vm = FakeLume(tmp_path)
    vm._boot()
    vm._slot.close()  # simulate an interrupted owner
    disk = vm.storage / vm.name / "disk.img"
    disk.rename(disk.with_name("original"))
    disk.touch()
    next_vm = FakeLume(tmp_path)
    with pytest.raises(HostUnavailable, match="manually"):
        next_vm._boot()
    assert not next_vm.calls and disk.exists()


def test_busy_slot_waits_and_missing_seed_stops_batch(tmp_path, monkeypatch):
    from duplexcua.envs.macos import provider
    from duplexcua.envs.macos.suite import MacosRuntime

    monkeypatch.setattr(provider, "LEASE_POLL_S", .01)
    first, other = FakeLume(tmp_path), FakeLume(tmp_path)
    first._boot()

    async def run():
        waiting = asyncio.create_task(other.boot())
        await asyncio.sleep(.05)
        assert not waiting.done() and not other.calls
        first._cleanup()
        await asyncio.wait_for(waiting, 2)
        await other.close()

    asyncio.run(run())
    (other.storage / other.seed / "disk.img").unlink()
    with pytest.raises(MacosRuntime.fatal, match="configured seed"):
        asyncio.run(other.boot())


def test_repeated_clone_failure_does_not_use_item_attempts(tmp_path, monkeypatch):
    from duplexcua.envs.macos import provider
    from duplexcua.envs.macos.suite import MacosRuntime

    vm = FakeLume(tmp_path)
    monkeypatch.setattr(provider, "LEASE_POLL_S", .01)
    run = vm._run

    def fail(command, *args, **kwargs):
        if command == "clone":
            vm.calls.append(command)
            raise TimeoutError
        return run(command, *args, **kwargs)

    monkeypatch.setattr(vm, "_run", fail)
    with pytest.raises(MacosRuntime.fatal, match="twice"):
        asyncio.run(vm.boot())
    assert vm.calls.count("clone") == 2


def test_doctor_reaps_only_unlocked_orphans(tmp_path):
    active, orphan, probe = (FakeLume(tmp_path) for _ in range(3))
    for vm in (active, orphan, probe):
        vm.slots = 2
    active._boot()
    orphan._boot()
    orphan._slot.close()
    probe.recover()
    assert (active.storage / active.name).is_dir()
    assert not (orphan.storage / orphan.name).exists()
    active._cleanup()
