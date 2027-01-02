"""The batch driver: order, attempts and their records, retries, stop rules and resumption, with a stand-in
for the trial runner; then two real trials on fakes."""
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
import yaml

from duplexcua.agents import registry
from duplexcua.api import SessionError, TraceHeader, TrialPolicy
from duplexcua.envs.web.provider import ProviderError
from duplexcua.runner import batch as B
from duplexcua.runner.budget import RunLimits, read_spent
from duplexcua.runner.plan import build_plan
from duplexcua.runner.trial import TrialResult, session_failure
from duplexcua.trace import TraceWriter, validate_trace
from tests.cli.helpers import KEY, FakeRuntime, ScriptedSession, Sessions, card, completes, server_fails, write_dataset
from tests.runtime.support import SPEAKER

CARDS = {c["item_id"]: c for c in (card("board-01-control", "board"), card("notes-01-control", "notes"),
                                    card("board-02-control", "board"), card("notes-02-control", "notes"))}
OK = TrialResult("completed", "terminate")
INVALID = TrialResult("invalid", "invalid", "SessionError: the session closed before the trial ended", "infra", "trial")
QUOTA = TrialResult("quota_exhausted", "quota_exhausted", "SessionError: no credit", "quota", "setup", stop_run=True)
BUG = TrialResult("invalid", "invalid", "KeyError: 'x'", "client_error", "trial")
DIAGNOSTIC = TrialResult("invalid", "invalid", "SessionError: unexpected binary frame", "protocol", "trial")
LIMITED = TrialResult("invalid", "invalid", f"SessionError: slow down {KEY}", "rate_limited", "trial",
                      rate_limit={"where": "handshake", "code": 429, "retry_after_s": 2.0})
LIMITED_STOP = TrialResult("invalid", "invalid", "SessionError: slow down", "rate_limited", "trial",
                           rate_limit={"where": "response", "code": "rate_limit"}, stop_run=True)


def make_plan(item_ids):
    return build_plan(suite="web", language="en", voice="synthetic", tasks="all", item_ids=item_ids,
                      model={"protocol": "demo"}, model_digest="0" * 64, adapter="demo", system="demo",
                      profile=FakeRuntime.profile, dataset={"revision": "r1"}, environment={"package": {}})


class Stub:
    """Stands in for ``Runner.run_trial``: plays the scripted results of each item and writes the files a
    trial with a clock would write."""

    def __init__(self, **results):
        self.results, self.calls = {k.replace("_", "-"): list(v) for k, v in results.items()}, []

    async def __call__(self, card, *, session, env, library, out_dir, effect_field_tiers, ledger, meta):
        item_id = card["item_id"]
        self.calls.append(item_id)
        queue = self.results.get(item_id) or [OK]
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, BaseException):
            raise result
        if result.stage != "setup":  # a failure before the clock leaves no files
            with TraceWriter(out_dir / "trace.jsonl", TraceHeader(suite="web", item_id=item_id)) as writer:
                if result.client_error:
                    writer.write("x.runner.client_error", 1.0, error=result.error, traceback=["a.py:1 in f"])
                elif result.outcome == "invalid":
                    writer.write("infra_failure", 1.0, outcome="invalid", error=result.error)
                    if result.rate_limit:
                        writer.write("x.runner.rate_limited", 1.0, **result.rate_limit)
                writer.write("episode_end", 2.0, reason=result.reason)
            (out_dir / "meta.json").write_text(json.dumps({"item_id": item_id, "end_reason": result.reason, **meta}))
            (out_dir / "final_state.json").write_text("{}")
            (out_dir / "observations").mkdir()
            (out_dir / "observations" / "0001.txt").write_text("page")
        return result


def make_batch(tmp_path, stub, item_ids=tuple(CARDS), secrets=()):
    root = write_dataset(tmp_path / "data", list(CARDS.values()))
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    runtime, lines = FakeRuntime(), []
    session = type("S", (), {"secrets": lambda self: tuple(secrets), "info": SimpleNamespace(policy=TrialPolicy())})
    batch = B.Batch(run_dir, make_plan(list(item_ids)), CARDS, runtime=runtime, session_factory=session,
                    libraries={i: root / "audio/web/synthetic" / SPEAKER for i in CARDS}, meta={"dataset": {"revision": "r1"}},
                    log=lines.append)
    batch.runner.run_trial = stub
    return batch, runtime, run_dir, lines


def failures(run_dir, item_id):
    return [json.loads((d / "failure.json").read_text()) for d in B.attempt_dirs(run_dir / "trials" / item_id)]


def test_trials_run_grouped_by_application_and_results_are_promoted(tmp_path):
    stub = Stub()
    batch, runtime, run_dir, _ = make_batch(tmp_path, stub)
    result = batch.run()
    assert stub.calls == ["board-01-control", "board-02-control", "notes-01-control", "notes-02-control"]
    assert result.completed == stub.calls and result.exit_code == 0 and result.attempts == 4
    trial = run_dir / "trials" / "board-01-control"
    assert sorted(p.name for p in trial.iterdir()) == ["final_state.json", "meta.json", "observations", "trace.jsonl"]
    assert json.loads((trial / "meta.json").read_text())["dataset"] == {"revision": "r1"}
    assert runtime.restored == [["board", "notes"]]
    state = json.loads((run_dir / "run.json").read_text())
    assert state["state"] == "finished" and state["completed"] == stub.calls
    assert B.run_status(run_dir, list(CARDS))["completed"] == list(CARDS)


def test_an_invalid_attempt_is_kept_and_the_item_is_tried_again(tmp_path):
    stub = Stub(board_01_control=[INVALID, LIMITED, OK])
    batch, _, run_dir, lines = make_batch(tmp_path, stub, ["board-01-control"], secrets=[KEY])
    result = batch.run()
    assert stub.calls == ["board-01-control"] * 3 and result.completed == ["board-01-control"]
    first, second = failures(run_dir, "board-01-control")
    assert first["version"] == 1 and first["item_id"] == "board-01-control" and first["attempt"] == 1
    assert first["outcome"] == "invalid" and first["reasons"] == [INVALID.error]
    assert (first["kind"], first["stage"]) == ("infra", "trial")
    assert second["kind"] == "rate_limited" and second["rate_limit"][0]["retry_after_s"] == 2.0
    assert KEY not in json.dumps(second) and "[removed]" in second["reasons"][0]
    attempt = run_dir / "trials/board-01-control/attempts/1"
    assert validate_trace(attempt / "trace.jsonl") == [] and (attempt / "meta.json").is_file()
    assert not (run_dir / "trials/board-01-control/.attempt").exists()
    assert any("attempt 1 of 3 gave no result" in line for line in lines)


def test_three_invalid_attempts_end_the_item_and_a_resume_skips_it(tmp_path):
    stub = Stub(board_01_control=[INVALID])
    batch, _, run_dir, _ = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    result = batch.run()
    assert stub.calls == ["board-01-control"] * 3 + ["notes-01-control"]
    assert result.failed == ["board-01-control"] and result.exit_code == 0
    assert [f["attempt"] for f in failures(run_dir, "board-01-control")] == [1, 2, 3]
    assert B.item_state(run_dir / "trials/board-01-control") == ("failed", 3)
    again = Stub()
    batch, _, _, lines = make_batch(tmp_path, again, ["board-01-control", "notes-01-control"])
    result = batch.run(resume=True)
    assert again.calls == [] and result.skipped_exhausted == ["board-01-control"]
    assert result.skipped_done == ["notes-01-control"] and any("failed 3 times, skipped" in line for line in lines)


def test_quota_stops_the_run_and_a_resume_continues_with_that_item(tmp_path):
    stub = Stub(board_02_control=[QUOTA])
    batch, runtime, run_dir, _ = make_batch(tmp_path, stub)
    result = batch.run()
    assert stub.calls == ["board-01-control", "board-02-control"]
    assert result.exit_code == 3 and "board-02-control" in result.stopped
    assert result.not_started == ["notes-01-control", "notes-02-control"]
    record, = failures(run_dir, "board-02-control")  # kept, with no files but the record: it failed before the clock
    assert (record["outcome"], record["kind"], record["stage"]) == ("quota_exhausted", "quota", "setup")
    assert record["reasons"] == [QUOTA.error] and runtime.restored == [["board"]]
    assert sorted(p.name for p in (run_dir / "trials/board-02-control/attempts/1").iterdir()) == ["failure.json"]
    assert B.item_state(run_dir / "trials/board-02-control") == ("pending", 0)  # it does not count as an attempt
    assert json.loads((run_dir / "run.json").read_text())["state"] == "stopped"
    again = Stub(board_02_control=[QUOTA, QUOTA, QUOTA, QUOTA, OK])
    for _ in range(4):  # no access to the model never uses up an item's attempts
        batch, _, _, _ = make_batch(tmp_path, again)
        assert batch.run(resume=True).exit_code == 3
    batch, _, _, _ = make_batch(tmp_path, again)
    result = batch.run(resume=True)
    assert again.calls == ["board-02-control"] * 5 + ["notes-01-control", "notes-02-control"]
    assert result.skipped_done == ["board-01-control"] and result.exit_code == 0
    assert [f["attempt"] for f in failures(run_dir, "board-02-control")] == [1, 2, 3, 4, 5]


def test_a_rate_limit_stops_the_run_for_a_protocol_that_declares_it(tmp_path):
    stub = Stub(board_01_control=[LIMITED_STOP, OK])
    batch, _, run_dir, lines = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    result = batch.run()
    assert stub.calls == ["board-01-control"] and result.exit_code == 3 and "slow down" in result.stopped
    assert result.not_started == ["notes-01-control"] and any("limited the rate" in line for line in lines)
    record, = failures(run_dir, "board-01-control")  # recorded as a failed attempt that counts
    assert (record["outcome"], record["kind"]) == ("invalid", "rate_limited")
    assert record["rate_limit"] == [{"where": "response", "code": "rate_limit"}]
    assert B.item_state(run_dir / "trials/board-01-control") == ("failed", 1)
    batch, _, _, _ = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    assert batch.run(resume=True).completed == ["board-01-control", "notes-01-control"]


def test_a_protocol_diagnostic_is_not_retried_until_the_next_invocation(tmp_path):
    stub = Stub(board_01_control=[DIAGNOSTIC])
    batch, _, run_dir, lines = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    result = batch.run()
    assert stub.calls == ["board-01-control", "notes-01-control"]
    assert result.protocol_errors == ["board-01-control"] and result.client_errors == [] and result.exit_code == 4
    record, = failures(run_dir, "board-01-control")
    assert (record["kind"], record["reasons"]) == ("protocol", [DIAGNOSTIC.error]) and "traceback" not in record
    assert any("broke the protocol, not tried again" in line for line in lines)


def test_session_failures_map_to_the_outcomes_of_the_earlier_driver():
    plain, stops = TrialPolicy(), TrialPolicy(rate_limit_stops_run=True)
    limit = {"where": "response", "code": "rate_limit_exceeded"}

    def facts(exc, policy=plain):
        r = session_failure(exc, policy, "trial")
        return r.outcome, r.kind, r.retry, r.stop_run

    assert facts(SessionError("socket closed")) == ("invalid", "infra", True, False)
    assert facts(SessionError("no credit", "quota")) == ("quota_exhausted", "quota", False, True)
    assert facts(SessionError("bad frame", "protocol")) == ("invalid", "protocol", False, False)
    assert facts(SessionError("bad request", "client")) == ("invalid", "client_error", False, False)
    limited = SessionError("slow down", "rate_limit", details={"rate_limit": limit})
    assert facts(limited) == ("invalid", "rate_limited", True, False)
    assert facts(limited, stops) == ("invalid", "rate_limited", False, True)
    assert session_failure(limited, plain, "close").rate_limit == limit
    bare = session_failure(SessionError("429", "rate_limit", where="connect", status=429, retry_after_s=2.0), stops, "setup")
    assert bare.rate_limit == {"where": "connect", "code": 429, "retry_after_s": 2.0} and bare.stop_run
    declared = {p for p in registry.protocols() if _policy(p).rate_limit_stops_run}
    assert declared == {"qwen_realtime", "qwen_live", "delegating_realtime"}


def test_a_failure_of_our_own_code_is_not_retried_until_the_next_invocation(tmp_path):
    stub = Stub(board_01_control=[BUG])
    batch, _, run_dir, _ = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    result = batch.run()
    assert stub.calls == ["board-01-control", "notes-01-control"]
    assert result.client_errors == ["board-01-control"] and result.exit_code == 4
    record, = failures(run_dir, "board-01-control")
    assert (record["kind"], record["reasons"], record["traceback"]) == ("client_error", [BUG.error], ["a.py:1 in f"])
    again = Stub(board_01_control=[BUG])
    batch, _, _, _ = make_batch(tmp_path, again, ["board-01-control", "notes-01-control"])
    assert batch.run(resume=True).client_errors == ["board-01-control"] and again.calls == ["board-01-control"]
    assert len(failures(run_dir, "board-01-control")) == 2


def test_exceptions_of_the_setup_are_classified(tmp_path):
    stub = Stub(board_01_control=[aiohttp.ClientConnectionError("refused"), OK], notes_01_control=[KeyError("x")])
    batch, _, run_dir, _ = make_batch(tmp_path, stub, ["board-01-control", "notes-01-control"])
    result = batch.run()
    assert result.completed == ["board-01-control"] and result.client_errors == ["notes-01-control"]
    refused = failures(run_dir, "board-01-control")[0]
    assert (refused["kind"], refused["stage"], refused["reasons"]) == ("infra", "setup", ["ClientConnectionError: refused"])
    bug = failures(run_dir, "notes-01-control")[0]
    assert (bug["kind"], bug["stage"], bug["reasons"]) == ("client_error", "setup", ["KeyError: 'x'"])
    assert "test_batch.py" in bug["traceback"][-1]
    assert sorted(p.name for p in (run_dir / "trials/notes-01-control/attempts/1").iterdir()) == ["failure.json"]


def test_an_environment_that_cannot_be_reset_aborts_the_run(tmp_path):
    stub = Stub(board_02_control=[ProviderError("reset of board failed 3 times")])
    batch, runtime, run_dir, _ = make_batch(tmp_path, stub)
    with pytest.raises(B.BatchError, match="reset of board failed 3 times"):
        batch.run()
    assert stub.calls == ["board-01-control", "board-02-control"] and runtime.restored == []
    assert json.loads((run_dir / "run.json").read_text())["state"] == "failed"
    assert B.item_state(run_dir / "trials/board-02-control") == ("pending", 0)


def test_a_leftover_work_directory_is_discarded(tmp_path):
    batch, _, run_dir, _ = make_batch(tmp_path, Stub(), ["board-01-control"])
    work = run_dir / "trials/board-01-control/.attempt"
    work.mkdir(parents=True)
    (work / "trace.jsonl").write_text("partial")
    assert B.item_state(run_dir / "trials/board-01-control") == ("pending", 0)
    batch.run()
    assert not work.exists() and validate_trace(run_dir / "trials/board-01-control/trace.jsonl") == []


def test_the_run_lock_excludes_a_second_invocation(tmp_path):
    with B.run_lock(tmp_path):
        with pytest.raises(B.BatchError, match="another duplexcua run"):
            with B.run_lock(tmp_path):
                pass
    with B.run_lock(tmp_path):
        pass


def test_real_trials_on_fakes_with_a_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    cards = {c["item_id"]: c for c in (card("demo-01-control"), card("demo-02-control"))}
    root = write_dataset(tmp_path / "data", list(cards.values()))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    runtime, sessions = FakeRuntime(), Sessions(server_fails, completes, completes)
    batch = B.Batch(run_dir, make_plan(list(cards)), cards, runtime=runtime, session_factory=sessions,
                    libraries={i: root / "audio/web/synthetic" / SPEAKER for i in cards}, log=lambda line: None)
    result = batch.run()
    assert result.completed == list(cards) and sessions.made == 3
    record, = failures(run_dir, "demo-01-control")
    assert record["outcome"] == "invalid" and "scripted failure" in record["reasons"][0]
    attempt_meta = json.loads((run_dir / "trials/demo-01-control/attempts/1/meta.json").read_text())
    assert attempt_meta["end_reason"] == "invalid" and attempt_meta["audio"]["source"] == "synthetic"
    meta = json.loads((run_dir / "trials/demo-01-control/meta.json").read_text())
    assert meta["outcome"] == "completed" and meta["environment"]["env_api"] == "1"
    assert (run_dir / "ledger.jsonl").is_file()
    assert KEY not in "".join(p.read_text() for p in run_dir.rglob("*") if p.is_file() and p.suffix in (".json", ".jsonl"))
    # lock, reset and release once per attempt; the applications are restored once more at the end
    assert [kind for kind, _ in runtime.provider.log] == ["lease", "release"] * 3 and runtime.restored == [["demo"]]


# ------------------------------------------------------------------ the session's declared policy, end to end
EXAMPLES = Path(__file__).resolve().parents[2] / "configs" / "examples"


def _policy(protocol):
    """The trial policy the protocol's session declares (from its example profile; no connection is opened)."""
    profile = {k: v for k, v in yaml.safe_load((EXAMPLES / f"{protocol}.yaml").read_text()).items() if k != "name"}
    return registry.create_session(profile).info.policy


class PolicySession(ScriptedSession):
    """The scripted reference server behind a session that declares another protocol's trial policy."""

    def __init__(self, script, policy):
        super().__init__(script)
        self.info = replace(self.info, policy=policy, usage_unit="tokens")
        self.cancelled = 0

    async def cancel_response(self):
        self.cancelled += 1
        await super().cancel_response()

    def connection_seconds(self):
        return 1.5


async def limited(s, e):
    if e["type"] == "input_audio_buffer.append" and s.appends == 5:
        await s.send({"type": "error", "error": {"type": "rate_limit_exceeded", "message": "scripted limit"}})


async def finishes_mid_response(s, e):
    """One action, then a completion declared by a response that does not end: the outcome is decided while
    a response is in progress."""
    if e["type"] == "input_audio_buffer.append" and s.appends == 18:
        await s.created("r1")
        await s.call("r1", "fc1", "c1", "browser_click", {"target": "e1"})
        await s.done("r1")
    elif e["type"] == "response.create":
        await s.created("r2")
        await s.call("r2", "fc2", "c2", "finish_task", {"answer": "done"})


def limited_batch(run_dir, plan, cards, root, limits, seconds=10.0):
    """A batch of real trials whose sessions report ``seconds`` of connection time."""
    made, lines = [], []

    class Timed(ScriptedSession):
        def connection_seconds(self):
            return seconds

    def sessions():
        made.append(Timed(completes))
        return made[-1]

    batch = B.Batch(run_dir, plan, cards, runtime=FakeRuntime(), session_factory=sessions, limits=limits,
                    libraries={i: root / "audio/web/synthetic" / SPEAKER for i in cards}, log=lines.append)
    return batch, made, lines


def test_a_limit_covers_all_invocations_and_counts_each_attempt_once(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    cards = {c["item_id"]: c for c in (card(f"demo-0{n}-control") for n in range(1, 5))}
    root, run_dir, plan = write_dataset(tmp_path / "data", list(cards.values())), tmp_path / "run", make_plan(list(cards))
    run_dir.mkdir()
    ledger = run_dir / "ledger.jsonl"
    # 10 s per trial and a limit of 15: the first trial fits, the second reaches the limit and has no result
    batch, made, lines = limited_batch(run_dir, plan, cards, root, RunLimits(max_connection_s=15.0))
    result = batch.run()
    assert (result.exit_code, result.limit_reached, result.completed) == (3, True, ["demo-01-control"]) and len(made) == 2
    assert read_spent(ledger).connection_s == 20.0 and "10 s connected" in next(l for l in lines if "completed (" in l)
    record, = failures(run_dir, "demo-02-control")
    assert (record["kind"], record["outcome"]) == ("budget", "quota_exhausted")
    state = json.loads((run_dir / "run.json").read_text())
    assert state["limits"] == {"max_cost_usd": None, "max_connection_s": 15.0}
    assert state["used"]["connection_s"] == 20.0 and state["used"]["cost_usd"] > 0
    # the same limit again: nothing is started and nothing is added
    batch, made, _ = limited_batch(run_dir, plan, cards, root, RunLimits(max_connection_s=15.0))
    assert batch.run(resume=True).exit_code == 3 and read_spent(ledger).connection_s == 20.0
    # a higher limit: the earlier 20 s count once, so 35 allows one more trial, and 45 the next
    batch, _, _ = limited_batch(run_dir, plan, cards, root, RunLimits(max_connection_s=35.0))
    result = batch.run(resume=True)
    assert result.completed == ["demo-02-control"] and result.limit_reached and read_spent(ledger).connection_s == 40.0
    batch, _, _ = limited_batch(run_dir, plan, cards, root, RunLimits(max_connection_s=55.0))
    result = batch.run(resume=True)
    assert result.completed == ["demo-03-control"] and read_spent(ledger).connection_s == 60.0
    # without a limit the run completes
    batch, _, _ = limited_batch(run_dir, plan, cards, root, RunLimits())
    assert batch.run(resume=True).exit_code == 0 and read_spent(ledger).connection_s == 70.0
    assert B.run_status(run_dir, list(cards))["completed"] == list(cards)


def test_an_interrupted_attempt_leaves_its_connection_time(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    cards = {"demo-01-control": card("demo-01-control")}
    root, run_dir = write_dataset(tmp_path / "data", list(cards.values())), tmp_path / "run"
    run_dir.mkdir()
    batch, _, _ = limited_batch(run_dir, make_plan(list(cards)), cards, root, RunLimits())

    async def interrupted(*args):
        raise asyncio.CancelledError  # what Ctrl-C does to the running trial

    monkeypatch.setattr(batch.runner, "_supervise", interrupted)
    with pytest.raises(asyncio.CancelledError):
        batch.run()
    assert read_spent(run_dir / "ledger.jsonl").connection_s == 10.0


@pytest.mark.parametrize("protocol", registry.protocols())
def test_the_declared_policy_of_every_protocol_reaches_runner_and_environment(tmp_path, monkeypatch, protocol):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    declared = _policy(protocol)
    policy = replace(declared, finish_grace_s=min(declared.finish_grace_s, 0.2))  # keep the test short
    cards = {c["item_id"]: c for c in (card("demo-01-control"), card("demo-02-control"), card("demo-03-control"))}
    root = write_dataset(tmp_path / "data", list(cards.values()))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    runtime, made = FakeRuntime(), []

    def sessions():
        made.append(PolicySession([finishes_mid_response, limited, completes][min(len(made), 2)], policy))
        return made[-1]

    lines = []
    batch = B.Batch(run_dir, make_plan(list(cards)), cards, runtime=runtime, session_factory=sessions,
                    libraries={i: root / "audio/web/synthetic" / SPEAKER for i in cards}, log=lines.append)
    result = batch.run()
    # the environment of every attempt was built for the session's policy
    assert runtime.policies == [s.info.policy for s in made] and all(p == policy for p in runtime.policies)
    assert {env.settings.screenshots for env in runtime.environments} == {policy.screenshots}
    first = run_dir / "trials/demo-01-control"
    events = [json.loads(line) for line in (first / "trace.jsonl").read_text().splitlines()]
    returns = [e for e in events if e["kind"] == "tool_return" and e["name"] == "browser_click"]
    assert returns and json.loads((first / "meta.json").read_text())["end_reason"] == "terminate"
    if policy.screenshots == "hash_only":  # no pixels on disk
        assert not list(first.rglob("*.png")) and all(r["screenshot"] is None for r in returns)
    else:
        assert all((first / r["screenshot"]).is_file() for r in returns)
    # the runner: a response in progress at the end is cancelled only where the protocol can cancel
    assert made[0].cancelled == (1 if policy.cancel_at_end else 0)
    # every attempt, failed ones included, leaves its connection time in the ledger of the run
    ledger = [json.loads(line) for line in (run_dir / "ledger.jsonl").read_text().splitlines()]
    assert [row["conn_s"] for row in ledger] == [1.5] * len(made)
    # the batch: a rate limit ends the run where the protocol's evaluation always stopped, else the item is retried
    record, = failures(run_dir, "demo-02-control")
    assert (record["kind"], record["stage"]) == ("rate_limited", "trial") and record["rate_limit"]
    if policy.rate_limit_stops_run:
        assert result.exit_code == 3 and result.completed == ["demo-01-control"] and len(made) == 2
        assert result.not_started == ["demo-03-control"]
    else:
        assert result.exit_code == 0 and result.completed == list(cards) and len(made) == 4


def test_engine_startup_failure_is_scrubbed_and_has_frames(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    from duplexcua.api import SessionError

    item = "board-01-control"
    batch, runtime, run_dir, _ = make_batch(tmp_path, None, [item])
    monkeypatch.setenv("TEST_ENGINE_TOKEN", "sensitive-value")
    batch.credential_env = "TEST_ENGINE_TOKEN"

    @asynccontextmanager
    async def broken(*args):
        raise SessionError("sensitive-value", "client", details={"engine_frames": ["session.py:1 in start"]})
        yield

    runtime.voice_context = broken
    assert batch.run().client_errors == [item]
    record, = failures(run_dir, item)
    assert "sensitive-value" not in json.dumps(record)
    assert record["traceback"] == ["session.py:1 in start"]


def test_the_next_attempt_waits_after_a_failure_of_the_models_session(tmp_path, retry_waits):
    """A provider that closes or refuses sessions is often in the same state a few seconds later, and may hold
    repeated failed sessions against the account. A failure on this host is tried again at once."""
    from dataclasses import replace

    closed = replace(INVALID, provider=True)
    limited = replace(LIMITED, provider=True, rate_limit={"retry_after_s": 300.0})
    assert [B.retry_wait_s(closed, n) for n in (1, 2)] == [30.0, 120.0]
    assert B.retry_wait_s(limited, 1) == 300.0 and B.retry_wait_s(replace(limited, rate_limit={"retry_after_s": 9e9}), 1) == 600.0
    assert B.retry_wait_s(INVALID, 1) == 0.0  # not the provider's: the environment, the macOS guard

    stub = Stub(board_01_control=[closed, closed, OK])
    batch, _, _, lines = make_batch(tmp_path, stub, ["board-01-control"])
    assert batch.run().completed == ["board-01-control"] and retry_waits == [30.0, 120.0]
    assert any("attempt 1 of 3 gave no result" in line and "trying again in 30 s" in line for line in lines)
