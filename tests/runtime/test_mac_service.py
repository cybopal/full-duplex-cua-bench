"""Exercise the built image protocol locally without starting native automation."""
import asyncio
import hashlib
from pathlib import Path
import runpy
import sys

import pytest

from duplexcua.envs.macos import service
from duplexcua.envs.macos.ax import Renderer, slim_interface_result
from duplexcua.envs.macos.catalog import BY_NAME, validate


@pytest.fixture
def image(tmp_path, monkeypatch):
    build = runpy.run_path(str(Path(__file__).resolve().parents[2] / "env-images/macos/build.py"))["build"]
    path = tmp_path / "guest.pyz"
    digest = build(path)
    assert digest == build(tmp_path / "second.pyz")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    monkeypatch.setattr(service, "COMMAND", str(path))
    return digest


class Local:
    def ssh(self):
        return [sys.executable, "-I", "-B"]


def test_service_version_and_fail_closed(image):
    async def run():
        guest = service.GuestClient(Local(), image)
        try:
            info = await guest.connect()
            assert info["api"] == "1.0"
            assert info["allow_commands"] is False
            assert len(info["tools"]) == 19
            assert (await guest.request("clock"))["guest_monotonic_s"] > 0
            with pytest.raises(service.GuestError):
                await guest.request("tool.call", name="observe", arguments={}, call_id="x")
            with pytest.raises(service.GuestError, match="unavailable"):
                await guest.request("clock")
        finally:
            await guest.close()
    asyncio.run(run())


def test_service_wrong_image_closed_before_session(image):
    async def run():
        guest = service.GuestClient(Local(), "0" * 64)
        with pytest.raises(service.GuestMismatch, match="mismatch"):
            await guest.connect()
        assert guest.process is None
    asyncio.run(run())


@pytest.mark.parametrize("name,args", [("command_start", {}), ("screenshot", {}),
                                       ("observe", {"cursor": "x"}), ("observe", {"filters": ["F1", "F1"]}),
                                       ("select_many", {"element_ids": []}), ("move_pointer", {"x": True})])
def test_disabled_tools_and_invalid_arguments(name, args):
    assert not any(t.startswith("command_") or t == "screenshot" for t in BY_NAME)
    with pytest.raises(ValueError):
        validate(name, args)


def test_observation_slimming_and_size_limit():
    renderer = Renderer()
    result = dict(elements=[dict(id=1, role="AXButton", title="box=1.5", enabled=None,
                                 bounds=dict(x=1.5, y=-1.5, width=100, height=20))], observation_id="one")
    original = renderer.response("observe", {}, result)
    slim = slim_interface_result(original)
    assert "box=2,-2,100,20" in slim["content"][0]["text"]
    assert "enabled=null" not in slim["content"][0]["text"]
    assert "box=1.5,-1.5,100,20" in original["content"][0]["text"]
    assert '"box=1.5"' in slim["content"][0]["text"]
    with pytest.raises(ValueError, match="AX_RESPONSE_LIMIT"):
        Renderer(50).response("observe", {}, result)


@pytest.mark.parametrize("application", ["textedit", "notes", "reminders"])
def test_packaged_setup_workers_reject_empty_actions(image, tmp_path, application):
    import json
    import subprocess
    import zipfile

    path = tmp_path / "invalid.json"
    path.write_text('{"schema":1,"actions":[]}')
    with zipfile.ZipFile(service.COMMAND) as archive:
        assert [name for name in archive.namelist() if name.endswith((".json", ".tgz"))] == ["guest/guard/deny.json"]
        assert any(name.startswith(application + "/") and name.endswith(".js") for name in archive.namelist())
    result = subprocess.run([sys.executable, "-I", "-B", service.COMMAND, "--worker",
                             application + ".entry", str(path)], capture_output=True, timeout=10)
    assert result.returncode and not result.stderr
    assert json.loads(result.stdout)["error"]["code"] == "INVALID_ARGUMENT"


def test_cancelled_poll_drains_its_own_reply():
    async def run():
        client = service.GuestClient(Local(), "test")
        client.process = object()
        sent, ready = asyncio.Event(), asyncio.Event()
        seen = []

        async def exchange(payload, method, timeout):
            seen.append((method, client.sequence))
            sent.set()
            await ready.wait()
            return {"ok": True}

        client._exchange = exchange
        poll = asyncio.create_task(client.request("health"))
        await sent.wait()
        poll.cancel()
        final = asyncio.create_task(client.request("quiesce"))
        await asyncio.sleep(0)
        assert seen == [("health", 1)]
        ready.set()
        with pytest.raises(asyncio.CancelledError):
            await poll
        assert await final == {"ok": True}
        assert seen == [("health", 1), ("quiesce", 2)]
    asyncio.run(run())


def test_incomplete_audit_retains_violations_and_never_hides_service_failure():
    module = Path(__file__).resolve().parents[2] / "env-images/macos/guest/guard/validation.py"
    status = runpy.run_path(str(module))["validation_status"]
    row = {"ok": False, "guard_alive": False, "policy_violations": [{"event": "policy_violation"}]}
    live = status(row)
    assert live["guard_incomplete"] and live["guard_alive"] and live["ok"]
    assert live["guard_audit"] == row
    assert live["policy_violations"] == row["policy_violations"]
    assert not status(dict(row, service_ok=False), sealed=True)["ok"]


def test_guard_waits_for_five_continuous_quiet_seconds():
    module = Path(__file__).resolve().parents[2] / "env-images/macos/guest/guard/prepare.py"
    settle = runpy.run_path(str(module))["settle"]
    now = [0]
    stopped = []
    result = settle(lambda: [123] if now[0] == 4 else [], stopped.append,
                    clock=lambda: now[0], sleep=lambda duration: now.__setitem__(0, now[0] + duration))
    assert now[0] == 10 and stopped == [123] and result["quiet_s"] == 5


def test_large_state_and_following_frame_are_separate():
    import json
    from types import SimpleNamespace

    async def run():
        reader = asyncio.StreamReader(limit=service.LIMIT)
        writer = SimpleNamespace(write=lambda _: None, drain=lambda: asyncio.sleep(0))
        client = service.GuestClient(Local(), "digest")
        client.process = SimpleNamespace(stdin=writer, stdout=reader)
        value = "x" * (21 * 1024**2)
        raw = json.dumps({"api": service.API, "seq": 1, "result": {"data": value}}).encode()
        header = dict(api=service.API, seq=1, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        reader.feed_data(json.dumps(header).encode() + b"\n" + raw + b"\n")
        reader.feed_data(json.dumps(dict(api=service.API, seq=2, result={})).encode() + b"\n")
        assert (await client.request("collect"))["data"] == value
        assert await client.request("health") == {}
        header.update(seq=3, bytes=service.MAX_STATE_BYTES + 1)
        reader.feed_data(json.dumps(header).encode() + b"\n")
        with pytest.raises(service.GuestError, match="header"):
            await client.request("collect")
        assert client.failed
    asyncio.run(run())


def test_extra_configuration_resolves_only_an_unambiguous_filename():
    from duplexcua.envs.macos.env import extra_config
    path = "/example/Report.pdf"
    config = {"pdf_paths": [path]}
    target = dict(path=path, inventory="desktop_files", collect_field="pdf_paths", literal_separators=False)
    for names in ([], ["REPORT.pdf", "report.pdf"], ["Report.pdf", "report.pdf"], ["../report.pdf"]):
        assert extra_config(config, {"desktop_files": names}, target) == config
    assert extra_config(config, {"desktop_files": ["report.pdf"]}, target) == {"pdf_paths": ["/example/report.pdf"]}
    assert config == {"pdf_paths": [path]}


def test_packaged_inspection_checks_config_before_native_access(image):
    import subprocess

    result = subprocess.run([sys.executable, "-I", "-B", service.COMMAND, "--collect", "reminders"],
                            input=b'{"app":"example"}', capture_output=True, timeout=10)
    assert result.returncode and b"unexpected application collection settings" in result.stderr


@pytest.mark.parametrize("response", ["timeout", "bad json", "[]"])
def test_collector_failure_is_a_state_envelope(monkeypatch, response):
    import importlib.util
    import subprocess

    package = Path(__file__).resolve().parents[2] / "env-images/macos/guest"
    spec = importlib.util.spec_from_file_location("guest_fixture", package / "__init__.py")
    monkeypatch.setitem(sys.modules, "guest_fixture", importlib.util.module_from_spec(spec))
    from guest_fixture import collect

    def broken(*args, **kwargs):
        if response == "timeout":
            raise subprocess.TimeoutExpired("worker", 240)
        return subprocess.CompletedProcess("worker", 0, response.encode(), b"")

    monkeypatch.setattr(subprocess, "run", broken)
    record = collect.state("notes", {})
    assert record["collect_ok"] is False and len(record["collect_errors"]) == 1


def test_incremental_live_audit_matches_full_history(tmp_path, monkeypatch):
    import importlib.util
    import json

    package = Path(__file__).resolve().parents[2] / "env-images/macos/guest/guard"
    spec = importlib.util.spec_from_file_location("guard_fixture", package / "__init__.py")
    monkeypatch.setitem(sys.modules, "guard_fixture", importlib.util.module_from_spec(spec))
    from guard_fixture import audit, watch

    path = tmp_path / "audit.jsonl"
    log = audit.LiveLog(path, "trial")
    rows = []
    now = 0
    monkeypatch.setattr(audit.time, "monotonic", lambda: now)
    for event, now in [("started", 0), ("execution_started", 1), ("execution_ready", 1), ("ready", 1),
                       ("heartbeat", 2), ("panel_sample_unknown", 3), ("policy_violation", 3),
                       ("app_self_exec", 4), ("heartbeat", 8), ("guard_error", 9)]:
        row = dict(seq=len(rows) + 1, event=event, guest_monotonic_s=now, run_id="trial",
                   judging_mode="validation", execution_required=True)
        with path.open("a") as f:
            f.write(json.dumps(row))
        previous = log.offset
        log.read()
        assert log.offset == previous
        with path.open("a") as f:
            f.write("\n")
        rows.append(row)
        assert log.read() == watch.audit_rows(rows, "trial", now)
    with monkeypatch.context() as patch:
        patch.setattr(audit.json, "loads", lambda _: pytest.fail("parsed an old row"))
        assert log.read()["last_seq"] == len(rows)
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="truncated"):
        log.read()
