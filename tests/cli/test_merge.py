"""Merging runs: two runs on an invented dataset, combined, scored like one; and what is refused."""
import json

import pytest

from duplexcua.cli import run
from duplexcua.cli.main import main
from duplexcua.runner import merge as G
from duplexcua.runner.model_profile import load_judge
from duplexcua.runner.plan import read_plan
from duplexcua.scoring.judge import JudgeConfig, write_judge_record
from tests.cli.helpers import KEY, FakeRuntime, Sessions, card, no_credit, write_dataset, write_model

CARDS = [card("demo-01-control"), card("demo-02-control"), card("other-01-control", app="other")]


@pytest.fixture
def go(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("DEMO_MODEL_KEY", KEY)
    monkeypatch.setenv("DUPLEXCUA_DATA", str(write_dataset(tmp_path / "data", CARDS)))
    monkeypatch.chdir(tmp_path)

    def start(name, tasks, sessions=None, **model):
        status = run.run(suite="web", model=str(write_model(tmp_path / "model.json", name="demo-system", **model)),
                         tasks=tasks, voice="synthetic", out=str(tmp_path / name), runtime=FakeRuntime(),
                         session_factory=sessions or Sessions(), log=lambda line: None)
        return tmp_path / name, status
    return start


def verdicts(run_dir):
    return {r["item_id"]: r for r in map(json.loads, (run_dir / "scores/verdicts.jsonl").read_text().splitlines())}


def test_runs_per_application_become_one_run(go, tmp_path, capsys):
    whole, _ = go("whole", "all")
    a, _ = go("a", "app:demo")
    b, _ = go("b", "app:other")
    before = {p: p.read_bytes() for part in (a, b) for p in part.rglob("*") if p.is_file()}
    assert main(["merge", str(a), str(b), "--out", "merged"]) == 0
    assert "3 items of 2 runs are in merged" in capsys.readouterr().out
    merged = tmp_path / "merged"
    plan = read_plan(merged)
    assert plan["item_ids"] == ["demo-01-control", "demo-02-control", "other-01-control"] and plan["tasks"] == "merged"
    assert [(p["run"], p["item_ids"]) for p in plan["merged_from"]] == [
        ("a", ["demo-01-control", "demo-02-control"]), ("b", ["other-01-control"])]
    assert "merge_mismatch" not in plan and all(len(p["plan_sha256"]) == 64 for p in plan["merged_from"])
    trace = "trials/demo-01-control/trace.jsonl"
    assert (merged / trace).samefile(a / trace)  # linked, not copied
    assert (merged / "ledger.jsonl").read_text() == (a / "ledger.jsonl").read_text() + (b / "ledger.jsonl").read_text()
    assert main(["score", str(merged)]) == 0
    out = capsys.readouterr().out
    assert "merged from 2 runs: a, b" in out and "3 items planned: 3 with a result" in out
    report, expected = (json.loads((d / "scores/report.json").read_text()) for d in (merged, whole))
    assert report["metrics"] == expected["metrics"] and report["counts"] == expected["counts"]
    assert verdicts(merged)["other-01-control"] == verdicts(b)["other-01-control"]
    assert {p: p.read_bytes() for p in before} == before  # the parts are untouched
    # merging a merged run names the original parts
    c, _ = go("c", "demo-01-control")
    G.merge_runs([merged, c], tmp_path / "again", prefer="first")
    assert [p["run"] for p in read_plan(tmp_path / "again")["merged_from"]] == ["a", "b"]


def test_an_item_of_two_runs_needs_a_rule(go, tmp_path, capsys):
    a, _ = go("a", "demo-01-control")
    b, status = go("b", "app:demo", Sessions(no_credit))
    assert status == 3  # b has no result yet for either item
    assert main(["merge", str(a), str(b), "--out", "m"]) == 2
    assert "--prefer" in capsys.readouterr().err and not (tmp_path / "m").exists()
    G.merge_runs([b, a], tmp_path / "m1", prefer="first")
    assert (tmp_path / "m1/trials/demo-01-control/trace.jsonl").samefile(a / "trials/demo-01-control/trace.jsonl")
    assert main(["merge", str(b), str(a), "--out", "m2", "--prefer", "latest"]) == 0
    assert "1 of them have no result yet" in capsys.readouterr().out
    c, _ = go("c", "demo-01-control")
    meta = "trials/demo-01-control/meta.json"
    for run_dir, started in ((a, "2031-01-02T00:00:00+00:00"), (c, "2031-01-01T00:00:00+00:00")):
        record = json.loads((run_dir / meta).read_text())
        (run_dir / meta).write_text(json.dumps({**record, "started_utc": started}))
    for prefer, runs, winner in (("latest", [c, a], a), ("first", [c, a], c)):
        G.merge_runs(runs, tmp_path / f"m-{prefer}", prefer=prefer)
        assert (tmp_path / f"m-{prefer}" / meta).samefile(winner / meta)


def test_runs_under_different_conditions_are_refused(go, tmp_path, capsys):
    a, _ = go("a", "app:demo")
    b, _ = go("b", "app:other", output_voice="alto")
    assert main(["merge", str(a), str(b), "--out", "m"]) == 2
    err = capsys.readouterr().err
    assert "model profile: a has " in err and "--allow-mismatch" in err and not (tmp_path / "m").exists()
    assert main(["merge", str(a), str(b), "--out", "m", "--allow-mismatch"]) == 0
    assert "the runs differ in model_config_sha256" in capsys.readouterr().out
    assert set(read_plan(tmp_path / "m")["merge_mismatch"]["model_config_sha256"]) == {"a", "b"}
    assert main(["score", "m"]) == 0 and "WARNING - the merged runs differ" in capsys.readouterr().out
    # suite, language and voice cannot be mixed at all
    c, _ = go("c", "app:other")
    plan = json.loads((c / "plan.json").read_text())
    (c / "plan.json").write_text(json.dumps({**plan, "voice": "human"}))
    with pytest.raises(G.MergeError, match="voice: a has synthetic, c has human(.|\n)*cannot be merged"):
        G.merge_runs([a, c], tmp_path / "n", allow_mismatch=True)
    for dirs, message in (([a], "at least two"), ([a, a], "same directory name")):
        with pytest.raises(G.MergeError, match=message):
            G.merge_runs(dirs, tmp_path / "n")
    with pytest.raises(G.MergeError, match="not empty"):
        G.merge_runs([a, b], tmp_path / "m")
    with pytest.raises(G.MergeError, match="inside one of the runs"):
        G.merge_runs([a, b], a / "m")


def test_stored_judge_answers_come_along(go, tmp_path):
    a, _ = go("a", "app:demo")
    b, _ = go("b", "app:other")
    for part in (a, b):
        (part / G.JUDGE_CACHE).mkdir(parents=True)
        (part / G.JUDGE_CACHE / f"{part.name}.json").write_text("{}")
        write_judge_record(part, JudgeConfig(mode="live", model="judge-model", base_url="https://judge.demo/v1"))
    G.merge_runs([a, b], tmp_path / "m")
    assert sorted(p.name for p in (tmp_path / "m" / G.JUDGE_CACHE).iterdir()) == ["a.json", "b.json"]
    config = load_judge("cache", tmp_path / "m")
    assert (config.mode, config.model) == ("cache", "judge-model")
    write_judge_record(b, JudgeConfig(mode="live", model="another", base_url="https://judge.demo/v1"))
    G.merge_runs([a, b], tmp_path / "n")
    assert not (tmp_path / "n" / G.JUDGE_RECORD).exists()  # two judges: the user has to name one
