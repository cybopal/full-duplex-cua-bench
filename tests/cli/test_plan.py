"""Task selection, the plan record, resumption checks and voice binding, on an invented dataset."""
import json

import pytest

from duplexcua.cli.main import main
from duplexcua.envs.web.profile import WEB_PROFILE
from duplexcua.runner import plan as P
from duplexcua.runner.voices import VoiceError, bind_voices, opening_texts
from duplexcua.tasks import Dataset
from tests.cli.helpers import HUMAN_SPEAKER, card, write_dataset
from tests.runtime.support import SPEAKER

CARDS = [card("board-01-control", "board"), card("notes-01-control", "notes"),
         {**card("board-02-A-stop", "board", "board-02"), "type": "stop",
          "events": [{"event_id": "e1", "type": "stop", "text": "Stop, leave it."}]},
         card("notes-02-control", "notes")]
IDS = [c["item_id"] for c in CARDS]
SUBSETS = {"quickstart": ["notes-01-control", "board-01-control"],
           "described": {"description": "two notes items", "item_ids": ["notes-02-control"]}}


@pytest.fixture
def data(tmp_path):
    return write_dataset(tmp_path / "data", CARDS, subsets=SUBSETS, human=True)


def select(data, spec):
    return P.select_items(Dataset(data), "web", "en", spec)


def test_selection_forms(data, tmp_path):
    assert select(data, "all") == IDS
    assert select(data, "quickstart") == SUBSETS["quickstart"]  # a subset keeps the order the dataset gives
    assert select(data, "described") == ["notes-02-control"]
    assert select(data, " notes-02-control, board-01-control ") == ["notes-02-control", "board-01-control"]
    assert select(data, "app:board") == ["board-01-control", "board-02-A-stop"]
    assert select(data, "type:control,app:notes") == ["notes-01-control", "notes-02-control"]
    assert select(data, "type:stop,type:control,app:board") == ["board-01-control", "board-02-A-stop"]
    listing = tmp_path / "ids.txt"
    listing.write_text("# my picks\nnotes-02-control\n\nboard-02-A-stop  # the stop item\n")
    assert select(data, str(listing)) == ["notes-02-control", "board-02-A-stop"]


@pytest.mark.parametrize("spec, message", [
    ("", "empty"),
    ("smoke", "not an item id, a file, or a subset of this dataset \\(subsets: described, quickstart\\)"),
    ("notes-01-contrl", "did you mean notes-01-control"),
    ("notes-01-control,notes-01-control", "more than once"),
    ("type:dance", "unknown item type 'dance'"),
    ("app:wiki", "unknown application 'wiki'. Applications: board, notes"),
    ("type:stop,app:notes", "no web/en item matches"),
])
def test_selections_that_are_refused(data, spec, message):
    with pytest.raises(P.PlanError, match=message):
        select(data, spec)


def test_a_subset_that_names_unknown_items_is_a_dataset_error(data):
    (data / "tasks/web/subsets.json").write_text(json.dumps({"quickstart": ["gone-01-control"], "bad": "x"}))
    with pytest.raises(P.PlanError, match="subset 'bad'"):
        select(data, "quickstart")
    (data / "tasks/web/subsets.json").write_text(json.dumps({"quickstart": ["gone-01-control"]}))
    with pytest.raises(P.PlanError, match="of the subset 'quickstart' are not in the dataset"):
        select(data, "quickstart")


def test_order_by_application():
    apps = {"a1": "x", "b1": "y", "a2": "x", "c1": "z", "b2": "y"}
    assert P.order_by_app(["a1", "b1", "a2", "c1", "b2"], apps) == ["a1", "a2", "b1", "b2", "c1"]


def make_plan(**changes):
    fields = dict(suite="web", language="en", voice="human", tasks="quickstart", item_ids=["a", "b"],
                  model={"protocol": "demo", "model": "m", "api_key_env": "K"}, model_digest="1" * 64,
                  adapter="demo", system="m", profile=WEB_PROFILE, dataset={"revision": "v1", "commit": "abc"},
                  environment={"package": {"lock_sha256": "2" * 64, "env_api": "1"}},
                  voice_binding={"assignment_sha256": "3" * 64}, code_version="9.9")
    return P.build_plan(**{**fields, **changes})


def test_the_plan_records_what_a_run_depends_on(tmp_path):
    plan = make_plan()
    assert plan["version"] == 1 and plan["item_ids"] == ["a", "b"] and plan["max_attempts"] == 3
    assert plan["code_version"] == "9.9" and plan["dataset"]["revision"] == "v1"
    assert plan["model_config_sha256"] == "1" * 64 and plan["environment"]["package"]["env_api"] == "1"
    assert plan["platform_profile_sha256"] == P.digest(WEB_PROFILE) and len(plan["platform_profile_sha256"]) == 64
    P.write_plan(tmp_path, plan)
    assert P.read_plan(tmp_path) == plan
    with pytest.raises(P.PlanError, match="distinct"):
        make_plan(item_ids=["a", "a"])
    with pytest.raises(P.PlanError, match="not a run directory"):
        P.read_plan(tmp_path / "absent")


def test_a_resumed_run_must_have_the_same_plan():
    saved = make_plan()
    P.check_resume(saved, {**make_plan(), "created_utc": "later"})
    changed = make_plan(item_ids=["a"], dataset={"revision": "v2", "commit": "abc"}, model_digest="9" * 64,
                        environment={"package": {"lock_sha256": "2" * 64, "env_api": "2"}})
    assert P.differences(saved, changed) == ["dataset.revision", "environment.package", "item_ids",
                                             "model_config_sha256"]
    with pytest.raises(P.PlanError, match="Differing: dataset.revision, environment.package, item_ids"):
        P.check_resume(saved, changed)


def test_dataset_identity(tmp_path):
    assert P.dataset_identity(tmp_path) == {"repo": None, "revision": None, "commit": None,
                                            "sha256sums_sha256": None, "verified": None}
    (tmp_path / P.DATASET_RECORD).write_text(json.dumps({"repo": "r", "revision": "v1", "commit": "c", "verified": True,
                                                         "sha256sums_sha256": "s", "fetched_utc": "t"}))
    assert P.dataset_identity(tmp_path) == {"repo": "r", "revision": "v1", "commit": "c", "sha256sums_sha256": "s",
                                            "verified": True}


# ------------------------------------------------------------------------------------------- voices
def bind(data, voice, ids=("notes-01-control",)):
    return bind_voices(data, "web", "en", voice, Dataset(data).cards("web", "en"), ids)


def test_each_item_gets_the_library_of_its_voice(data):
    synthetic = bind(data, "synthetic", IDS)
    assert set(synthetic.libraries) == set(IDS) and synthetic.record == {}
    assert synthetic.libraries["notes-01-control"] == data / "audio/web/synthetic" / SPEAKER
    human = bind(data, "human")
    assert human.libraries == {"notes-01-control": data / "audio/web/human" / HUMAN_SPEAKER}
    assert set(human.record) == {"assignment_sha256", "pins_sha256"}
    assert opening_texts({"opening": [{"text": "a"}, {"segments": [{"text": "b"}, {"text": "c"}]}]}) == ["a", "b", "c"]
    assert json.loads((data / "tasks/web/en.jsonl").read_text().splitlines()[0])["user_voice"] == SPEAKER  # untouched


def test_inconsistent_voice_data_is_refused(data):
    with pytest.raises(VoiceError, match="voice must be one of"):
        bind(data, "robot")
    manifests, library = data / "manifests/web", data / "audio/web/human" / HUMAN_SPEAKER
    original = (manifests / "voices.csv").read_text()
    (manifests / "voices.csv").write_text(original.replace(f"en,notes-02-control,{HUMAN_SPEAKER},{SPEAKER}\n", ""))
    with pytest.raises(VoiceError, match="does not cover exactly"):
        bind(data, "human")
    (manifests / "voices.csv").write_text(original.replace(f"notes-01-control,{HUMAN_SPEAKER},{SPEAKER}",
                                                          f"notes-01-control,{HUMAN_SPEAKER},other_voice"))
    with pytest.raises(VoiceError, match="does not match the item card"):
        bind(data, "human")
    (manifests / "voices.csv").write_text(original)
    (manifests / "voice_pins.json").write_text(json.dumps({HUMAN_SPEAKER: "0" * 64}))
    with pytest.raises(VoiceError, match="not the pinned recording"):
        bind(data, "human")
    (manifests / "voice_pins.json").unlink()
    with pytest.raises(VoiceError, match="voice_pins.json"):
        bind(data, "human")
    (data / "audio/web/synthetic" / SPEAKER).rename(data / "audio/web/synthetic/elsewhere")
    with pytest.raises(VoiceError, match="clip library .* is missing"):
        bind(data, "synthetic")
    assert library.is_dir()


# ------------------------------------------------------------------------------------------- tasks commands
def test_tasks_list_and_show(data, capsys, monkeypatch):
    monkeypatch.setenv("DUPLEXCUA_DATA", str(data))
    assert main(["tasks", "list", "--tasks", "app:board"]) == 0
    out = capsys.readouterr().out
    assert "board-02-A-stop   stop" in out and "2 item(s)." in out and "quickstart (2)" in out
    assert main(["tasks", "list", "--json", "--data", str(data)]) == 0
    assert [row["item_id"] for row in json.loads(capsys.readouterr().out)] == IDS
    assert main(["tasks", "show", "notes-01-control"]) == 0
    assert json.loads(capsys.readouterr().out)["opening"][0]["text"] == CARDS[1]["opening"][0]["text"]
    assert main(["tasks", "show", "nothing"]) == 2 and "unknown web/en item" in capsys.readouterr().err
    assert main(["tasks", "list", "--lang", "zh"]) == 2 and "dataset file not found" in capsys.readouterr().err


def test_default_profile_resumes_existing_plans_and_changed_options_do_not():
    from dataclasses import replace

    saved = {**make_plan(), "platform_profile_sha256": "1997866b14089227ed0f7a2821ce67cf85942262417d445479096ea6c18fb491"}
    P.check_resume(saved, make_plan())
    for profile in (replace(WEB_PROFILE, tool_records="staged"),
                    replace(WEB_PROFILE, audio=replace(WEB_PROFILE.audio, keep_audio=True))):
        with pytest.raises(P.PlanError, match="platform_profile_sha256"):
            P.check_resume(saved, {**make_plan(), "platform_profile_sha256": P.digest(profile)})


def test_output_is_written_line_by_line_even_into_a_pipe(monkeypatch):
    """Progress lines must not wait in a buffer when the output is piped, for example into `tee`."""
    import io
    import sys

    from duplexcua.cli.main import main

    piped = io.TextIOWrapper(io.BytesIO())
    assert not piped.line_buffering
    monkeypatch.setattr(sys, "stdout", piped)
    assert main(["--version"]) == 0
    assert piped.line_buffering and piped.buffer.getvalue().startswith(b"duplexcua ")
