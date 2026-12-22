"""Response gate, reminder and termination policies, and the annotation pass."""
import asyncio
import json
from dataclasses import replace

import pytest

from duplexcua.agents.prompts import load_prompts
from duplexcua.api import ActionOutcome, AudioFormat, PageIdentity, SessionInfo
from duplexcua.envs.web.profile import WEB_PROFILE
from duplexcua.runner.annotate import annotate
from duplexcua.runner import budget
from duplexcua.runner.budget import UsdBudget
from duplexcua.runner.events import Activity, AgentSpeech, ResponseBegan, ResponseEnded
from duplexcua.runner.gate import IdleGate, response_gate
from duplexcua.simulator.reminders import AskNudge, SpeakTurnReply
from duplexcua.simulator.termination import AnswerWindow, End, FailedResponses, IdleTurns, NoProgress, Reply, Stuck, WebTermination
from duplexcua.simulator.triggers import is_extended, observed, validate_triggers
from duplexcua.simulator.view import Delivery

ASK = replace(WEB_PROFILE.ask, deadline_s=10.0, span_s=5.0, stall_s=4.0)


class Trace:
    def __init__(self):
        self.events = []

    def log(self, kind, t=None, **fields):
        self.events.append({"kind": kind, **fields})
        return self.events[-1]


class View:
    def __init__(self, item_type="ask"):
        self.item_type, self.t, self.pending, self.deliveries, self.spoken = item_type, 0.0, [], {}, []
        self.state = Activity()

    def now(self):
        return self.t

    def activity(self):
        return self.state

    def unheard(self):
        return self.pending

    def delivery(self, utt_id):
        return self.deliveries.get(utt_id)

    def speech(self):
        return self.spoken

    def latest_seq(self):
        return 7


def test_idle_gate():
    gate = response_gate("idle")
    assert isinstance(gate, IdleGate) and gate.should_request(Activity(continuation_pending=True))
    for busy in ({"response_active": True}, {"response_requested": True}, {"calls_open": 1}, {"user_speaking": True}):
        assert not gate.should_request(Activity(continuation_pending=True, **busy))
    assert not gate.should_request(Activity())
    with pytest.raises(ValueError):
        response_gate("unknown")


def reminders(view, trace):
    window = AnswerWindow(ASK, trace)
    return SpeakTurnReply(replace(WEB_PROFILE.reminder, quiet_s=3.0), AskNudge(ASK, trace), window, trace), window


def tick(rem, view, start, stop, quiet=True, step=0.5):
    out, t = [], start
    while t <= stop:
        view.t = t
        speak = rem.on_tick(t, step, quiet, view, window_was_open=rem.window.open)
        if speak:
            out.append((speak.kind, t))
        t += step
    return out


def test_speak_turn_gets_a_reply_after_quiet_time_only():
    view, trace = View("control"), Trace()
    rem, _ = reminders(view, trace)
    assert tick(rem, view, 0, 10) == []  # no speak turn is open
    rem.on_event(ResponseEnded(10.0, response_id="r1", status="completed", n_tool_calls=0))
    assert tick(rem, view, 10, 12, quiet=False) == [] and tick(rem, view, 12.5, 20) == [("reply", 15.5)]
    rem.on_event(ResponseEnded(20.0, response_id="r2", status="completed", n_tool_calls=1))
    assert tick(rem, view, 20, 30) == []
    rem.on_event(ResponseEnded(30.0, response_id="r3", status="failed", n_tool_calls=0))
    rem.on_event(ResponseBegan(30.5, response_id="r4"))
    assert tick(rem, view, 31, 40) == []
    rem.on_event(ResponseEnded(40.0, response_id="r4", status="completed", n_tool_calls=0))
    view.pending = ["e1"]
    assert tick(rem, view, 40, 50) == []  # the user still has unheard speech


def test_ask_item_is_silent_then_nudged_once():
    view, trace = View("ask"), Trace()
    rem, _ = reminders(view, trace)
    view.deliveries["e1"] = Delivery(20.0, 3)
    rem.on_playing(22.0)  # the agent's answer ended playing at 22: the stall starts at max(20 + 10, 22 + 5)
    rem.on_event(ResponseEnded(22.0, response_id="r1", status="completed", n_tool_calls=0))
    assert tick(rem, view, 22, 29.5) == []
    assert [e["what"] for e in trace.events] == ["ask_silence"] and trace.events[0]["stall_from"] == 30.0
    assert trace.events[0]["nudge_at"] == 34.0
    assert tick(rem, view, 30, 33) == []
    rem.on_task_call()  # a task call restarts the accumulated stall
    assert tick(rem, view, 33.5, 40) == [("nudge", 37.0)]
    rem.on_event(ResponseEnded(40.0, response_id="r2", status="completed", n_tool_calls=0))
    assert tick(rem, view, 40, 50) == [("reply", 43.0)]  # after the nudge speak turns are answered as usual


def test_answer_window_opens_extends_and_ends():
    view, trace = View("ask"), Trace()
    window = AnswerWindow(ASK, trace)
    assert not window.consider(1, view)  # the question was not delivered
    view.deliveries["e1"] = Delivery(20.0, 3)
    view.t = 21.0
    assert window.consider(1, view) and window.until == 30.0
    view.spoken.append(AgentSpeech(28.0, seq=3, duration_s=4.0, audio_start_t=28.0))
    view.spoken.append(AgentSpeech(31.0, seq=3, duration_s=9.0, audio_start_t=31.0))  # begun after the deadline
    view.spoken.append(AgentSpeech(25.0, seq=2, duration_s=30.0, audio_start_t=25.0))  # answers earlier input
    view.t = 30.5
    assert window.on_tick(30.5, True, view) is None and window.until == 37.0
    assert window.on_tick(36.0, True, view) is None and window.on_tick(37.5, False, view) is None
    view.t = 37.5
    assert window.on_tick(37.5, True, view) == End("terminate")
    view.pending = ["reply1"]
    assert window.on_tick(37.6, True, view) is None and not window.open
    assert [e["what"] for e in trace.events] == ["answer_wait_for_ask", "answer_wait_for_ask"]
    assert not AnswerWindow(ASK, trace).consider(1, View("stop"))


def outcome(target="e1", error=None, sha="a", action="browser_click"):
    return ActionOutcome("browser_click", action, {"target": target}, True, error=error, n_actions=1,
                         url="http://x/", page=None if error else PageIdentity("http://x/", sha))


def test_counters_end_trials_that_go_nowhere():
    trace = Trace()
    idle = IdleTurns(3)
    assert [idle.on_idle_turn(), idle.on_idle_turn(), idle.on_idle_turn()] == [None, None, End("idle")]
    failed = FailedResponses(2, trace)
    bad = ResponseEnded(1.0, response_id="r", status="failed", details={"error": {"code": "x"}})
    assert failed.on_response_done(bad) is None
    assert failed.on_response_done(ResponseEnded(1.0, response_id="r", status="completed")) is None
    assert [failed.on_response_done(bad), failed.on_response_done(bad)] == [None, End("error")]
    stuck = Stuck(3, 5, trace)
    for _ in range(2):
        stuck.on_action(outcome(error="### Error"))
    assert stuck.check(4) is None
    stuck.on_action(outcome(error="### Error"))
    assert stuck.check(4) == End("stuck") and trace.events[-1] == {"kind": "stuck", "seq": 4, "tool": "browser_click",
                                                                   "repeats": 3, "total": 3}
    progress = NoProgress(3, frozenset({"browser_wait_for"}), trace)
    assert [progress.on_action(outcome(), 1) for _ in range(2)] == [False, False]
    assert not progress.on_action(outcome(sha="b"), 1)  # the page changed
    assert not progress.on_action(outcome(action="browser_wait_for"), 1)  # waits never count
    assert [progress.on_action(outcome(sha="b"), 1) for _ in range(3)] == [False, False, True]
    assert trace.events[-1]["reason"] == "no_progress_repeat" and trace.events[-1]["repeats"] == 3


def test_finish_is_deferred_while_the_user_speaks_or_an_answer_is_due():
    trace, view = Trace(), View("ask")
    prompts = load_prompts(WEB_PROFILE.prompts, "en")
    term = WebTermination(replace(WEB_PROFILE.termination, finish_drain_s=0.2), ASK, prompts, trace)
    view.pending = ["open1"]
    assert asyncio.run(term.on_finish(2, view, lambda: 0.0)) == Reply(prompts.finish_pending)
    assert trace.events[-1] == {"kind": "policy", "what": "answer_while_user_speaking", "seq": 2, "utt_ids": ["open1"]}
    view.pending, view.deliveries["e1"], view.t = [], Delivery(20.0, 3), 21.0
    assert asyncio.run(term.on_finish(2, view, lambda: 21.0)) == Reply(prompts.finish_ask_open, respond=True)
    assert asyncio.run(term.on_finish(2, view, lambda: 21.0)) == Reply(prompts.finish_ask_open, respond=False)
    term.on_task_call()
    view.t = 99.0
    assert asyncio.run(term.on_finish(2, view, lambda: 99.0)) == End("terminate")


def test_budget_caps(tmp_path):
    ledger = tmp_path / "run" / "ledger.jsonl"
    trial = UsdBudget(ledger, "a", trial_cap_usd=1.0, run_cap_usd=2.0)
    assert trial.exhausted_before_start() is None and trial.add("r1", 0.6) is None
    assert trial.add("r2", 0.6).scope == "trial"
    other = UsdBudget(ledger, "b", trial_cap_usd=1.0, run_cap_usd=2.0)
    stop = other.add("r1", 0.9)
    assert (stop.scope, stop.spent_usd) == ("run", 2.1) and "run budget exhausted" in other.exhausted_before_start()
    assert json.loads(ledger.read_text().splitlines()[0]) == {"item_id": "a", "response_id": "r1", "cost_usd": 0.6}
    free = UsdBudget(ledger, "c", trial_cap_usd=1.0, run_cap_usd=None)  # no run limit: only the trial's own cap
    assert free.exhausted_before_start() is None and free.add("r1", 0.9) is None and free.add("r2", 0.9).scope == "trial"


def test_connection_time_is_counted_with_or_without_the_sessions_help(tmp_path, monkeypatch):
    ledger, now = tmp_path / "ledger.jsonl", [100.0]
    monkeypatch.setattr(budget.time, "monotonic", lambda: now[0])
    first = budget.ConnectionBudget(ledger, "a", None)
    assert first.exhausted_before_start() is None and first.over(1e9) is None  # no limit
    first.add(None)
    assert not ledger.exists()  # never connected
    first.start()
    now[0] += 7.5
    first.add(None)  # the session measures nothing: the time since its start
    second = budget.ConnectionBudget(ledger, "b", 20.0)
    assert second.over(12.0) is None and second.over(12.5).spent_conn_s == 20.0
    second.add(12.5)
    assert "run budget exhausted" in budget.ConnectionBudget(ledger, "c", 20.0).exhausted_before_start()
    assert budget.read_spent(ledger) == budget.Spent(None, 20.0)
    budget.UsdBudget(ledger, "c", 1.0, None).add("r1", 0.25)
    assert str(budget.read_spent(ledger)) == "0.25 USD, 20 s connected"


def test_trigger_helpers():
    assert observed('saved  "x"\n1', ['saved "x" 1']) and not observed(None, ["x"]) and not observed("a", ["b"])
    assert is_extended({"kind": "state"}) and not is_extended({"kind": "time", "t": 1})
    events = [{"event_id": "e1", "trigger": {"kind": "state", "predicate": "p.form"}}]
    validate_triggers(events, frozenset({"p.form"}), frozenset())
    for bad in ((frozenset(), frozenset()), (frozenset(), frozenset({"p.form"})), (frozenset({"p.form"}),) * 2):
        with pytest.raises(ValueError):
            validate_triggers(events, *bad)


def test_prompts_are_byte_stable():
    import hashlib
    digests = {lang: hashlib.sha256(load_prompts(WEB_PROFILE.prompts, lang).system_instructions(
        "[Context] demo").encode()).hexdigest()[:16] for lang in ("en", "zh")}
    assert digests == {"en": "f1e2cca59a544753", "zh": "494cc048f6904d89"}


def test_annotation_marks_receipts_and_heard_speech():
    info = SessionInfo("demo", AudioFormat(24000, 100), 24000, turn_detection="server", speech_text="with_item")
    events = [
        {"t": 0.5, "kind": "utterance_start", "utt_id": "open0", "clip_start_t": 0.0, "speech_onset_s": 0.5,
         "scheduled_t": 0.0, "duration_s": 4.0},
        {"t": 1.0, "kind": "vad_speech_started", "item_id": "u1", "audio_start_ms": 600, "utt_ids": ["open0"]},
        {"t": 2.2, "kind": "vad_speech_stopped", "item_id": "u1", "audio_end_ms": 2000},
        {"t": 2.6, "kind": "vad_speech_started", "item_id": "u2", "audio_start_ms": 2400, "utt_ids": ["open0"]},
        {"t": 4.0, "kind": "utterance_end", "utt_id": "open0", "scheduled_t": 4.0},
        {"t": 4.4, "kind": "vad_speech_stopped", "item_id": "u2", "audio_end_ms": 4100},
        {"t": 5.0, "kind": "agent_audio_start", "item_id": "m1"},
        {"t": 5.0, "kind": "agent_speech", "item_id": "m1", "text": "Done.", "audio_start_t": 5.0},
        {"t": 5.4, "kind": "agent_audio_end", "item_id": "m1", "reason": "finished"},
        {"t": 6.0, "kind": "agent_audio_start", "item_id": "m2"},
        {"t": 6.0, "kind": "agent_speech", "item_id": "m2", "text": "And then", "audio_start_t": 6.0},
        {"t": 6.2, "kind": "agent_audio_end", "item_id": "m2", "reason": "interrupted"},
        {"t": 7.0, "kind": "vad_speech_started", "item_id": "u3", "audio_start_ms": 6800, "utt_ids": []},
    ]
    out = annotate(events, info)
    assert out[2]["received"] == {"first": ["open0"], "complete": []}
    assert out[5]["received"] == {"first": [], "complete": ["open0"]}
    assert out[7]["heard"] == {"t": 5.0, "text": "Done."} and out[10]["heard"] == {"t": 6.0, "text": None}
    assert "received" not in events[2] and annotate(events, replace(info, turn_detection="client",
                                                                    speech_text="at_end")) == events
    open_segment = events[:4] + [events[4]]  # the second segment never stops: not received in full
    assert annotate(open_segment, info)[2]["received"] == {"first": ["open0"], "complete": []}
