"""``run`` -> ``score`` -> ``report`` on a synthetic dataset, scripted model sessions and a stand-in suite."""
import json
import math
from pathlib import Path

import pytest

from duplexcua.cli import report, run
from duplexcua.cli.errors import UserError
from duplexcua.cli.main import main
from duplexcua.runner.plan import PlanError
from tests.cli.helpers import (HUMAN_SPEAKER, KEY, FakeRuntime, Sessions, card, completes, no_credit, server_fails,
                               write_dataset, write_model)

CARDS = [card("demo-01-control"), card("demo-02-control"), card("other-01-control", app="other")]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("DEMO_MODEL_KEY", KEY)
    data = write_dataset(tmp_path / "data", CARDS, subsets={"quickstart": ["demo-01-control", "other-01-control"]},
                         human=True)
    monkeypatch.setenv("DUPLEXCUA_DATA", str(data))
    monkeypatch.chdir(tmp_path)
    return tmp_path, write_model(tmp_path / "model.json", name="demo-system")


def go(world, sessions, lines, **options):
    tmp_path, model = world
    if "out" not in options:
        options["out"] = str(tmp_path / "run")
    options.setdefault("runtime", FakeRuntime())
    return run.run(suite="web", model=str(model), tasks=options.pop("tasks", "quickstart"), voice="human",
                   session_factory=sessions, log=lines.append, **options)


def test_run_scores_and_reports(world, capsys):
    tmp_path, _ = world
    lines, runtime = [], FakeRuntime()
    assert go(world, Sessions(server_fails), lines, runtime=runtime) == 0
    run_dir = tmp_path / "run"
    plan = json.loads((run_dir / "plan.json").read_text())
    assert plan["item_ids"] == ["demo-01-control", "other-01-control"] and plan["tasks"] == "quickstart"
    assert (plan["suite"], plan["language"], plan["voice"], plan["system"], plan["adapter"]) == (
        "web", "en", "human", "demo-system", "openai_realtime")
    assert plan["model"]["api_key_env"] == "DEMO_MODEL_KEY" and len(plan["model_config_sha256"]) == 64
    assert len(plan["platform_profile_sha256"]) == 64 and plan["environment"] == runtime.identity()
    assert set(plan["voice_binding"]) == {"assignment_sha256", "pins_sha256"} and plan["max_attempts"] == 3
    assert plan["code_version"] and plan["dataset"]["verified"] is None
    # the first attempt failed at the provider, the item was tried again
    failure = json.loads((run_dir / "trials/demo-01-control/attempts/1/failure.json").read_text())
    assert failure["outcome"] == "invalid"
    meta = json.loads((run_dir / "trials/demo-01-control/meta.json").read_text())
    assert meta["audio"]["voice"] == HUMAN_SPEAKER and meta["audio"]["source"] == "human"
    assert meta["model_config_sha256"] == plan["model_config_sha256"] and meta["env_package"] == plan["environment"]
    assert meta["dataset"] == plan["dataset"]
    assert KEY not in (run_dir / "plan.json").read_text() + json.dumps(meta)
    assert "SUBSET: 2 of 3" in report.render(run_dir)
    scores = json.loads((run_dir / "scores/report.json").read_text())
    assert scores["selection"] == {"planned": 2, "suite_size": 3, "subset": True}
    assert scores["items"] == 2 and scores["metrics"]["task_success_pct"] == 100.0 and scores["errors"] == {}
    rows = [json.loads(line) for line in (run_dir / "scores/verdicts.jsonl").read_text().splitlines()]
    assert [r["item_id"] for r in rows] == plan["item_ids"] and all(r["task"] is True for r in rows)
    text = "\n".join(lines)
    assert "Task success" in text and "100.0%" in text and "The judge was off." in text
    for name in ("Action adjustment", "Responsiveness", "Interaction selectivity", "Autonomy"):
        assert name in text
    assert "warning: the dataset directory was not fetched" in text
    # the report command finds the newest run by itself and prints the same text
    assert main(["report"]) == 2 and "no run directory given" in capsys.readouterr().err
    lines = []
    assert go(world, Sessions(), lines, out=None, score=False) == 0
    newest, = (tmp_path / "runs").glob("web-demo-system-en-*")
    assert main(["score"]) == 0 and newest.name in capsys.readouterr().out
    assert main(["report"]) == 0
    assert capsys.readouterr().out.strip() == report.render(Path("runs") / newest.name).strip()
    assert main(["score", str(run_dir)]) == 0 and "Task success" in capsys.readouterr().out
    assert main(["report", str(run_dir), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["items"] == 2


def test_a_stopped_run_is_reported_and_resumed(world):
    tmp_path, _ = world
    lines = []
    assert go(world, Sessions(completes, no_credit), lines, tasks="all") == 3
    run_dir = tmp_path / "run"
    text = "\n".join(lines)
    assert "The run stopped early: demo-02-control" in text and "--resume" in text
    assert "2 planned items were not run and are not part of the numbers above" in text
    assert json.loads((run_dir / "scores/report.json").read_text())["status"] == "incomplete"
    # without --resume the directory is refused; with other arguments the plan differs
    with pytest.raises(UserError, match="already exists and is not empty"):
        go(world, Sessions(), [], tasks="all")
    with pytest.raises(PlanError, match="Differing: item_ids, tasks"):
        go(world, Sessions(), [], tasks="quickstart", resume=True)
    lines, sessions = [], Sessions()
    assert go(world, sessions, lines, tasks="all", resume=True) == 0
    assert sessions.made == 2  # one per remaining item
    assert "demo-01-control: has a result, skipped" in "\n".join(lines)
    assert json.loads((run_dir / "scores/report.json").read_text())["status"] != "incomplete"


def test_requests_that_cannot_run(world):
    tmp_path, model = world
    with pytest.raises(UserError, match="one trial at a time"):
        go(world, Sessions(), [], jobs=4)
    with pytest.raises(UserError, match="macOS suite requires --lang en"):
        run.run(suite="macos", model=str(model), tasks="all", language="zh")
    with pytest.raises(UserError, match="holds no run to resume"):
        go(world, Sessions(), [], resume=True, out=str(tmp_path / "nothing"))
    assert main(["run", "--suite", "web", "--model", str(tmp_path / "absent.yaml"), "--tasks", "all"]) == 2
    assert main(["report", str(tmp_path / "nothing")]) == 2


def test_a_run_that_reaches_its_limit_says_how_to_go_on(world):
    tmp_path, _ = world
    lines = []
    assert go(world, Sessions(), lines, tasks="all", max_connection_s=0.5) == 3
    text, out = "\n".join(lines), tmp_path / "run"
    assert "Limits of this run: 0.5 s of connection time" in text and "a limit of the run is reached" in text
    used = json.loads((out / "run.json").read_text())["used"]["connection_s"]
    assert used > 0.5 and f"--out {out} --resume --max-connection-seconds {math.ceil(2 * used)}" in text
    assert "Used by this run so far: " in text
    plan = json.loads((out / "plan.json").read_text())
    assert "limits" not in plan and plan["item_cost_cap_usd"] is None  # a limit may change on resumption
    lines = []
    assert go(world, Sessions(), lines, tasks="all", resume=True) == 0  # no limit any more
    text = "\n".join(lines)
    assert "the run had a limit before (0.5 s of connection time); now it has none" in text
    assert "used: " in text and "(all attempts)" in text
    with pytest.raises(UserError, match="does not know its prices(.|\n)*--max-connection-seconds"):
        go(world, Sessions(), [], max_cost_usd=5.0, out=str(tmp_path / "other"))
    with pytest.raises(UserError, match="must be a positive number"):
        go(world, Sessions(), [], max_connection_s=0.0, out=str(tmp_path / "other"))
    assert not (tmp_path / "other").exists()


def test_the_cost_limit_and_the_cost_cap_of_an_item(world):
    tmp_path, _ = world
    model = tmp_path / "official.json"
    model.write_text(json.dumps({"protocol": "openai_realtime", "model": "gpt-realtime-2.1"}))
    lines = []
    assert go((tmp_path, model), Sessions(), lines, tasks="all", max_cost_usd=0.0015) == 3
    assert "An item that costs more than 1.5 USD ends there" in "\n".join(lines)
    assert "--resume --max-cost-usd 0.01" in "\n".join(lines)
    assert json.loads((tmp_path / "run/plan.json").read_text())["item_cost_cap_usd"] == 1.5
    model.write_text(json.dumps({"protocol": "openai_realtime", "model": "gpt-realtime-2.1", "item_cost_cap_usd": 0.0001}))
    assert go((tmp_path, model), Sessions(), [], tasks="demo-01-control", out=str(tmp_path / "capped")) == 0
    meta = json.loads((tmp_path / "capped/trials/demo-01-control/meta.json").read_text())
    assert (meta["outcome"], meta["end_reason"]) == ("completed", "budget")  # a result, scored like any other
    assert meta["profile"]["budget"]["trial_cap_usd"] == 0.0001
    assert json.loads((tmp_path / "capped/scores/report.json").read_text())["items"] == 1


def test_the_judge_is_settled_before_the_first_trial(world, monkeypatch, capsys):
    tmp_path, _ = world
    monkeypatch.delenv("JUDGE_KEY", raising=False)
    judge = tmp_path / "judge.yaml"
    judge.write_text("endpoint: https://judge.demo/v1\nmodel: judge-model\napi_key_env: JUDGE_KEY\n")
    sessions = Sessions()
    with pytest.raises(UserError, match="JUDGE_KEY is not set(.|\n)*export JUDGE_KEY="):
        go(world, sessions, [], judge=str(judge))
    assert sessions.made == 0 and not (tmp_path / "run").exists()
    monkeypatch.setenv("JUDGE_KEY", KEY)
    lines = []
    assert go(world, sessions, lines, judge=str(judge), probe=False) == 0  # no item asks it anything
    assert not any("No judge is configured" in line for line in lines)
    assert main(["score", str(tmp_path / "run"), "--judge", "cache"]) == 0
    assert "Judge: judge-model (cache)" in capsys.readouterr().out  # the judge the run was scored with
    lines = []
    go(world, Sessions(), lines, out=str(tmp_path / "plain"))
    start = next(i for i, line in enumerate(lines) if "No judge is configured" in line)
    assert "marked incomplete" in lines[start] and not any("running" in line for line in lines[:start])
