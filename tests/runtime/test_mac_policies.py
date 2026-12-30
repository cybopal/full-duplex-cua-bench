"""Synthetic English voice trials, without a guest or model."""
import asyncio
import json
from types import SimpleNamespace

from duplexcua.api import TrialPolicy
from duplexcua.envs.macos.profile import MACOS_PROFILE as PROFILE
from duplexcua.runner.events import Activity, AgentSpeech, ClipEvent, PlaybackEnded, ResponseBegan, ResponseEnded, ResponseIdle
from duplexcua.simulator.policies import policies_for
from duplexcua.simulator.triggers import OperationTrigger
from duplexcua.simulator.view import Delivery


class Trace:
    def __init__(self):
        self.rows = []

    def log(self, kind, **fields):
        self.rows.append((kind, fields))


def make_rules():
    policy = TrialPolicy()
    rules = policies_for(PROFILE)
    trace = Trace()
    term = rules.termination(PROFILE.termination, PROFILE.ask, None, trace, policy)
    rem = rules.reminder(PROFILE, term, trace, policy, busy=lambda: False)
    return term, rem


def view(item_type="control"):
    return SimpleNamespace(activity=Activity, unheard=lambda: [], item_type=item_type,
                           delivery=lambda ident: Delivery(0, 0))


def test_idle_requires_speech_and_rearming_and_stops_at_two():
    _, rem = make_rules()
    trial = view()
    def tick(t):
        return rem.on_tick(t, .1, True, trial, window_was_open=False)
    rem.on_event(ResponseIdle(0))
    assert tick(0) is tick(6) is None
    rem.on_event(AgentSpeech(7, text="Testing", audio_start_t=6))
    for i in range(3):
        start = 10 * (i + 1)
        rem.on_event(ResponseIdle(start))
        assert tick(start) is None
        assert tick(start + 3.9) is None
        assert bool(tick(start + 4)) == (i < 2)
        if i < 2:
            rem.on_event(ClipEvent(start + 4, f"nudge-normal-{i + 1}", "nudge", "queued"))
        assert tick(start + 9) is None
    assert rem.count == 2


def test_stop_suppresses_only_after_firing():
    _, rem = make_rules()
    rem.spoken = True
    rem.arm()
    rem.on_tick(0, .1, True, view("stop"), window_was_open=False)
    rem.suppress("stop")
    assert rem.on_tick(5, .1, True, view("stop"), window_was_open=False) is None


def test_ask_needs_unbroken_idle():
    _, rem = make_rules()
    trial = view("ask")
    for t in (0, 44, 48, 49, 50, 68):
        trial.activity = lambda: Activity(calls_open=int(t == 48))
        assert not rem.on_tick(t, .1, True, trial, window_was_open=False)
    assert rem.on_tick(69, .1, True, trial, window_was_open=False).kind == "nudge"


def test_finish_needs_the_correct_response_and_no_cut():
    term, _ = make_rules()
    trial = view()
    trial.unheard = lambda: ["e1"]
    reply = asyncio.run(term.on_finish(0, trial, lambda: 0))
    assert json.loads(reply.text) == {"accepted": False, "pending_inputs": ["e1"]}
    trial.unheard = lambda: []
    for cut in (True, False):
        assert json.loads(asyncio.run(term.on_finish(0, trial, lambda: 0)).text)["accepted"]
        term.on_event(ResponseBegan(1, "new"))
        term.on_event(PlaybackEnded(2, response_id="old"))
        term.on_response_done(ResponseEnded(3, "new"))
        assert not term.on_tick(4, True, trial)
        term.on_event(PlaybackEnded(5, response_id="new", reason="interrupted" if cut else "finished"))
        assert bool(term.on_tick(6, True, trial)) != cut


def test_operations_wait_for_opening_ignore_speech_and_count_each_call_once():
    fired = []
    checks = SimpleNamespace(clock=SimpleNamespace(raw=lambda: 5), trace=Trace(),
                             pending=[dict(event_id="a", trigger=dict(kind="steps", count=2))])
    trigger = OperationTrigger(checks, lambda *args: fired.append(args), None)
    for name in ("say", "finish_task", "observe", "observe"):
        trigger.on_operation(name, name, {}, None)
    trigger.opening_complete()
    assert not fired
    trigger.on_operation("another", "observe", {}, None)
    trigger.consider()
    assert len(fired) == 1


def test_reader_requirement_cannot_be_bypassed_by_fallback():
    checks = SimpleNamespace(clock=SimpleNamespace(raw=lambda: 100), trace=Trace(),
                             pending=[dict(event_id="a", trigger=dict(kind="steps", count=1,
                                 require_prerequisite=True, fallback=dict(kind="elapsed", seconds=1)))])
    fired = []
    trigger = OperationTrigger(checks, lambda *args: fired.append(args), None)
    trigger.opening_complete()
    trigger.on_operation("one", "observe", {}, None)
    assert not fired
    trigger._reader_ready.add("a")
    trigger.consider()
    assert len(fired) == 1


def test_new_call_reopens_accepted_finish():
    term, _ = make_rules()
    term.accepted = True
    term.on_call_issued("observe")
    assert not term.accepted


def test_completed_empty_reply_is_protocol_specific():
    trial = view()
    from importlib import import_module
    for protocol, module in (("qwen_realtime", "qwen"), ("openai_realtime", "openai"), ("grok", "grok")):
        policy = import_module(f"duplexcua.agents.realtime.{module}").INFO.policy
        term = policies_for(PROFILE).termination(PROFILE.termination, PROFILE.ask, None, Trace(), policy)
        asyncio.run(term.on_finish(0, trial, lambda: 0))
        term.on_event(ResponseBegan(1, "final"))
        term.on_response_done(ResponseEnded(2, "final"))
        assert bool(term.on_tick(3, True, trial)) == (protocol == "qwen_realtime")
