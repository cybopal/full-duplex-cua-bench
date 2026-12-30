"""Exercise the macOS CLI without an endpoint, SSH, or a virtual machine."""
import json

import pytest

from duplexcua.cli import doctor, run, tasks
from duplexcua.cli.errors import UserError
from duplexcua.envs.macos import image
from duplexcua.envs.macos.suite import MacosRuntime
from duplexcua.runner.plan import PlanError
from duplexcua.runner.voices import VoiceError
from duplexcua.tasks import Dataset
from tests.cli.helpers import write_model
from tests.runtime.test_queued_audio import Guest, Script, library
from tests.tasks.test_macos_cards import macos_fields


@pytest.fixture
def world(tmp_path, monkeypatch):
    model = write_model(tmp_path / "model.json", name="demo")
    data = tmp_path / "data"
    cards = [macos_fields(task_id=f"notes-task-{n}", opening=[{"text": "Example"}]) for n in ("01", "02")]
    for folder in ("tasks", "manifests", "env"):
        (data / folder / "macos").mkdir(parents=True)
    for voice in ("human", "synthetic"):
        audio = data / "audio/macos" / voice
        audio.mkdir(parents=True)
        clips = library(audio)
    (data / "tasks/macos/en.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cards))
    (data / "tasks/macos/base_tasks.json").write_text("{}")
    (data / "env/macos/plans.json").write_text(json.dumps({
        "schema": "macos-setup-v1",
        "plans": {cards[0]["task_id"]: {"app": "notes", "setup": [], "collect": {}, "initial_checks": []}}}))
    (data / "manifests/macos/clips.json").write_text(json.dumps({
        source: {cards[0]["item_id"]: clips.records} for source in ("human", "synthetic")}))
    (data / "manifests/macos/speech_bounds.json").write_text(json.dumps(clips.bounds))
    monkeypatch.setattr(image, "check_host", lambda home: None)
    config = {"origin": {"archive": "hash"}, "service_digest": "guest", "identity": "private-key-path"}
    monkeypatch.setattr(image, "verified_deployment", lambda root: (None, config))
    monkeypatch.setattr(MacosRuntime, "environment", lambda *args: Guest())
    return dict(suite="macos", data=data, model=str(model), out=tmp_path / "run", tasks="supported",
                voice="human", score=False, session_factory=Script), config


@pytest.mark.parametrize("voice", ["human", "synthetic"])
def test_run_and_resume_pin_inputs(world, voice):
    args, config = world
    args["voice"] = voice
    assert run.run(**args) == 0
    path = args["out"]
    plan = json.loads((path / "plan.json").read_bytes())
    assert plan["item_ids"] == ["CTL-NT-01"] and "private-key-path" not in str(plan)
    assert plan["environment"]["service_digest"] == "guest"
    assert plan["suite_size"] == 2
    assert "commit" in plan["code"]
    assert ("speech_bounds.json" in plan["voice_binding"]) == (voice == "human")
    assert (path / "trials/CTL-NT-01/trace.jsonl").is_file()
    lines = []
    assert run.run(**args, resume=True, log=lines.append) == 0
    assert "has a result, skipped" in "\n".join(lines)
    config["service_digest"] = "other"
    with pytest.raises(PlanError, match="service_digest"):
        run.run(**args, resume=True)
    config["service_digest"] = "guest"
    setup = args["data"] / "env/macos/plans.json"
    setup.write_text(setup.read_text() + "\n")
    with pytest.raises(PlanError, match="setup_sha256"):
        run.run(**args, resume=True)


def test_supported_is_explicit(world):
    args, _ = world
    data = args["data"]
    assert len(tasks.rows(Dataset(data), "macos", "en")) == 2
    assert len(tasks.rows(Dataset(data), "macos", "en", "supported")) == 1
    check = doctor.macos_coverage(data)
    assert check.status == doctor.WARN and "1/2" in check.detail
    args["tasks"] = "all"
    with pytest.raises(UserError, match="unsupported macOS"):
        run.run(**args)
    assert not args["out"].exists()


def test_reject_corrupt_audio_before_boot(world):
    args, _ = world
    (args["data"] / "audio/macos/human/voice/opening.wav").write_bytes(b"changed")
    with pytest.raises(VoiceError, match="recording digest"):
        run.run(**args)
    assert not args["out"].exists()


def test_doctor_rejects_incompatible_audio_before_handshake(tmp_path, monkeypatch):
    path = tmp_path / "unsupported.json"
    path.write_text(json.dumps({"protocol": "nemotron", "model": "test", "api_key_env": "TEST_KEY",
                                "endpoint": "ws://127.0.0.1:9/v1/realtime"}))
    monkeypatch.setenv("TEST_KEY", "local-test")
    checks = doctor.model_checks(str(path), handshake=lambda _: pytest.fail("contacted endpoint"), suite="macos")
    assert checks[-1].name == "model audio" and checks[-1].status == doctor.FAIL
    assert "unsupported queued" in checks[-1].detail
