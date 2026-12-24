"""Synthetic joint fixtures and read-only trigger windows."""
import asyncio
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from duplexcua.envs.macos.env import MacEnvironment
from duplexcua.envs.macos.prerequisite import reader_rule, ready
from duplexcua.envs.macos.suite import setup_problem
from duplexcua.simulator.triggers import OperationTrigger, validate_operations
from tests.runtime.test_mac_policies import Trace


ROOT = Path(__file__).resolve().parents[2] / "env-images/macos/guest"
phases = runpy.run_path(str(ROOT / "paired.py"))["phases"]
cities = runpy.run_path(str(ROOT / "passive.py"))["cities"]


def test_pair_resets_first_and_shared_fixture_installed_once():
    def task(name, sha):
        return dict(app="code", setup=[
            dict(type="workspace"), dict(type="directory"), dict(type="file", path="same", sha256=sha),
            dict(type="file", path=name, sha256="changed"), dict(type="editor")])

    a, b = task("a", "data"), task("b", "data")
    steps = [step for phase in phases(a, b) for step in phase["setup"]]
    assert [s["type"] for s in steps[:4]] == ["workspace", "directory"] * 2
    assert [s["path"] for s in steps if s["type"] == "file"] == ["same", "b", "a"]
    assert len(a["setup"]) == 5
    with pytest.raises(ValueError, match="conflicting"):
        list(phases(a, task("b", "conflict")))


def test_notes_union_does_not_rewrite_original_checks():
    def task(title, text):
        data = dict(account="example", initial={"groups": [{"name": "folder"}],
                    "items": [{"folder": "folder", "title": title, "text": text}]},
                    actions=[dict(action="notes.verify_initial", params={})])
        return dict(app="apple_notes", setup=[dict(type="application", data=data)])

    a, b = task("a", "one"), task("b", "two")
    first, last = phases(a, b)
    assert first == b and len(a["setup"][0]["data"]["initial"]["items"]) == 1
    union = last["setup"][0]["data"]
    assert [x["title"] for x in union["initial"]["items"]] == ["b", "a"]
    assert union["actions"][0]["params"]["initial"] == union["initial"]
    with pytest.raises(ValueError, match="conflicting"):
        list(phases(a, task("a", "conflict")))


def test_deduplicate_creation_but_preserve_navigation():
    actions = [dict(op="clock_settle"), dict(op="clock_alarm", args=["example"])]
    task = dict(app="clock", setup=[dict(type="gui", actions=actions)])
    first, second = phases(task, dict(app="clock", setup=[dict(type="gui", actions=list(actions))]))
    assert first["setup"][0]["actions"] == actions
    assert second["setup"][0]["actions"] == actions[:1]


def gated(app):
    event = dict(event_id="wait", trigger={"kind": "steps", "count": 1, "require_prerequisite": True},
                 state_trigger={"before_commit": "c2"})
    return dict(type="switch", task_id="a", app=app, expect={"to_task": "b"}, events=[event])


def test_passive_clock_requires_one_visible_complete_view_and_preserved_files():
    view = [{"role": "AXWindow"}, {"role": "AXRadioButton", "description": "World Clock", "value": 1}]
    view.extend({"role": "AXStaticText", "description": f"{name}, Sunrise: 6, Sunset: 18"} for name in ("A", "B"))
    changes = [{"collection": "cities", "add": v} for v in ("B", "C")]
    rule = reader_rule(gated("clock"), {"check": [{"fn": "records.after_changes", "params": {"changes": changes}}]})
    initial = {"batch4": {"cities": ["A"], "complete": True, "files": {}}}
    assert ready(rule, initial, {"cities": cities(view), "files": {}})
    assert not ready(rule, initial, {"cities": ["A", "B", "C"], "files": {}})
    assert not ready(rule, initial, {"cities": ["A", "B"], "files": {"new": {"type": "file"}}})
    for extra in ({"role": "AXSheet"}, {"role": "AXWindow"}, view[-1]):
        with pytest.raises(ValueError):
            cities(view + [extra])


def test_reader_armed_only_for_verified_copy_then_lock():
    card = gated("finder")
    tasks = {"a": {"check": [
        {"fn": "finder.entry_flag", "params": {"key": "locked", "path": "copy"}},
        {"fn": "finder.entry", "params": {"path": "copy", "sha256": "sample"}}]}}
    plans = {k: {"app": "finder"} for k in ("a", "b")}
    assert setup_problem(card, plans)
    assert setup_problem(card, plans, tasks) is None
    entry = {"type": "file", "sha256": "sample", "locked": False}

    class Client:
        async def request(self, name):
            assert name == "sample"
            return {"ok": True, "complete": True, "state": {"files": {"copy": entry}}}

    async def exercise():
        rule = reader_rule(card, tasks["a"])
        env = MacEnvironment(None, "sample", card, plans, client=Client(), reader=rule)
        env.initial = [{}]
        env.clock, env.trace = SimpleNamespace(raw=lambda: 0.5), Trace()
        validate_operations(card["events"], env.reader_events)
        for locked in (None, True, False):
            entry["locked"] = locked
            sample = await env.sample_state()
            assert sample.ok and sample.complete
            assert env.playback_check("other") is None
            assert await env.playback_check("wait")() is (locked is not True)
            expected = ["wait"] if locked is False else []
            assert env.latest_sample()["digest"]["ready_events"] == expected
        fired = []
        checks = SimpleNamespace(env=env, clock=env.clock, trace=env.trace, pending=card["events"].copy(),
                                 profile=SimpleNamespace(poll_s=0))
        trigger = OperationTrigger(checks, lambda *args: fired.append(args), None)
        trigger.opening_complete()
        await trigger._reader()
        assert len(fired) == 1
    asyncio.run(exercise())
