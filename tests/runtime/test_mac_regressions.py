"""Boundary cases that a successful observation followed by finish does not exercise."""
import asyncio
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import pytest

from duplexcua.envs.macos.env import MacEnvironment
from duplexcua.envs.macos.service import GuestError
from duplexcua.scoring.final_state.office import persistent_content

GUEST = Path(__file__).resolve().parents[2] / "env-images/macos"


@pytest.mark.parametrize("app", ["music", "notes"])
def test_music_only_and_consecutive_unstable_observations(app, tmp_path):
    failure = {"ok": False, "error": {"code": "UNSTABLE_OBSERVATION"}}
    client = Obj(request=AsyncMock(return_value=failure))
    env = MacEnvironment(None, "digest", dict(type="control", task_id="a"), {"a": {"app": app}}, client=client)
    env.out, env.trace, env.origin = tmp_path, Mock(), 0

    async def run():
        for i in range(15):
            await env._execute_tool("observe", {}, str(i))
        assert not env.end_reason
        client.request.return_value = dict(failure, timeout_s=4)
        await env._execute_tool("observe", {}, "mixed")
        assert env.unstable_count == 0
        client.request.return_value = failure
        for i in range(15):
            await env._execute_tool("observe", {}, str(i))
        assert not env.end_reason
        await env._execute_tool("observe", {}, "last")
        assert env.end_reason == ("observation_unreadable" if app == "music" else None)
    asyncio.run(run())


@pytest.mark.parametrize("app", ["writer", "calc"])
def test_undo_requires_full_exports_and_tracks_extra_buffers(app, monkeypatch):
    monkeypatch.syspath_prepend(str(GUEST))
    office = importlib.import_module("guest.office")
    macro = importlib.import_module("guest.uno_evidence")
    url = "file:///example"
    monkeypatch.setattr(office, "running", lambda: True)

    def snapshot(extra="", uid="buffer"):
        xml = ('<o:document xmlns:o="urn:oasis:names:tc:opendocument:xmlns:office:1.0">'
               '<o:meta>generated</o:meta><o:body>' + extra + '</o:body></o:document>')
        return dict(url=url, runtime_uid=uid, full_document=macro.canonical(xml.encode()))

    rows = [snapshot()]
    monkeypatch.setattr(office, "query", lambda *args, **kw: dict(documents=rows))

    def read():
        state = dict(uno=dict(documents=[dict(url=url)]))
        office.preserve(app, state)
        return persistent_content(state)

    initial = read()
    rows[:] = [snapshot(uid="new-session")]
    assert initial == read()
    rows[:] = [snapshot("<annotation>changed</annotation>")]
    assert initial != read()
    rows[:] = [snapshot(), dict(snapshot(uid="extra"), url="")]
    assert initial != read()
    rows.append(snapshot())
    with pytest.raises(ValueError, match="duplicate"):
        read()

    client = Obj(request=AsyncMock(return_value=dict(collect_ok=True, collect_errors=[])))
    env = MacEnvironment(None, "digest", dict(type="undo", task_id="a"), {"a": {"app": app}}, client=client)
    for phase in ("initial", "final"):
        with pytest.raises(GuestError, match="preservation"):
            asyncio.run(env._collect(0, phase))
        assert client.request.call_args.kwargs["preserve"]


def test_focus_selects_primary_and_checks_active_component(monkeypatch):
    monkeypatch.syspath_prepend(str(GUEST))
    macro = importlib.import_module("guest.uno_evidence")
    primary, secondary = Mock(), Mock()
    primary.getURL.return_value = "file:///primary%20file"
    secondary.getURL.return_value = "file:///secondary"
    desktop = Mock()
    monkeypatch.setattr(macro, "documents", lambda _: [secondary, primary])
    desktop.getCurrentComponent.return_value = secondary
    assert not macro.focus(desktop, "/primary file")
    desktop.getCurrentComponent.return_value = primary
    assert macro.focus(desktop, "/primary file")
    frame = primary.getCurrentController().getFrame()
    assert frame.activate.call_count == frame.getContainerWindow().toFront.call_count == 2
    secondary.getCurrentController.assert_not_called()


@pytest.mark.parametrize("kind", ["menu", "dialog", "sheet"])
def test_cleanup_can_only_cancel_a_visible_blocker(kind, monkeypatch):
    monkeypatch.syspath_prepend(str(GUEST))
    ui = importlib.import_module("guest.office_ui")
    monkeypatch.setattr(ui, "application", lambda: Obj(processIdentifier=lambda: 12, isActive=lambda: True))
    monkeypatch.setattr(ui.time, "sleep", lambda _: None)
    attrs = {("app", "AXWindows"): ["window"], ("app", "AXMenuBar"): "bar", ("bar", "AXChildren"): ["item"]}
    key, value = {"menu": (("item", "AXSelected"), True), "dialog": (("window", "AXSubrole"), "AXDialog"),
                  "sheet": (("window", "AXSheets"), ["sheet"])}[kind]
    attrs[key] = value

    def cancel(node, action):
        assert action == "AXCancel"
        del attrs[key]
        return 0

    ax = Obj(AXUIElementCreateApplication=lambda pid: "app", AXUIElementSetMessagingTimeout=lambda *_: None,
             AXUIElementCopyAttributeValue=lambda node, name, _: (0, attrs.get((node, name))),
             AXUIElementPerformAction=cancel)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    monkeypatch.setitem(sys.modules, "Quartz", Obj(CGWindowListCopyWindowInfo=lambda *_: [],
                                                 kCGWindowListOptionOnScreenOnly=0, kCGNullWindowID=0))
    assert ui.dismiss() == [dict(kind=kind, method="cancel")]
    assert ui.dismiss() == []


def test_outside_save_never_opens_the_document(monkeypatch):
    monkeypatch.syspath_prepend(str(GUEST))
    macro = importlib.import_module("guest.uno_snapshot")
    doc = Obj(getURL=lambda: "file:///outside/test.odt")
    monkeypatch.setattr(macro, "enum", lambda _: [doc])
    monkeypatch.setattr(macro, "snapshot", lambda _: pytest.fail("unexpected document read"))
    assert macro.collect(Obj(Components=[]), ".odt") == [{"outside_save": True}]
