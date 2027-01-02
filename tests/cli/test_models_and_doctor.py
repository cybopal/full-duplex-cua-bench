"""Model and judge profiles, the handshake probe, the doctor's checks and the command line's error handling."""
import asyncio
import io
import ipaddress
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from duplexcua.api import SessionError, SessionRecord
from duplexcua.cli import doctor as D
from duplexcua.cli import judge as judge_checks
from duplexcua.cli import probe
from duplexcua.cli.errors import UserError
from duplexcua.cli.main import build_parser, main
from duplexcua.envs.web.profile import WEB_PROFILE
from duplexcua.runner import model_profile as M
from duplexcua.runner.plan import DATASET_RECORD
from duplexcua.scoring import judge as scoring_judge
from tests.cli.helpers import card, write_dataset

KEY = "sk-test-not-a-real-key"


def write(path, text):
    path.write_text(text)
    return path


def test_yaml_and_json_profiles_are_the_same_profile(tmp_path):
    yaml_profile = M.load_model_profile(write(tmp_path / "m.yaml", """
name: demo-system
protocol: openai_realtime
model: demo-voice
endpoint: wss://voice.demo/v1/realtime
api_key_env: DEMO_KEY
headers:
  X-Project: demo
output_voice: alto
"""))
    json_profile = M.load_model_profile(write(tmp_path / "m.json", json.dumps({
        "protocol": "openai_realtime", "model": "demo-voice", "endpoint": "wss://voice.demo/v1/realtime",
        "api_key_env": "DEMO_KEY", "headers": {"X-Project": "demo"}, "output_voice": "alto"})))
    assert yaml_profile.digest() == json_profile.digest() and yaml_profile.name == "demo-system"
    assert json_profile.name == "demo-voice" and yaml_profile.warnings == ()
    assert yaml_profile.fields == {
        "protocol": "openai_realtime", "model": "demo-voice", "endpoint": "wss://voice.demo/v1/realtime",
        "api_key_env": "DEMO_KEY", "headers": {"X-Project": "demo"}, "output_voice": "alto"}
    assert yaml_profile.public() == {"name": "demo-system", **yaml_profile.fields}
    other = M.load_model_profile(write(tmp_path / "o.yaml", "protocol: openai_realtime\nmodel: demo-voice\n"
                                                           "endpoint: wss://voice.demo/v2/realtime\n"))
    assert other.digest() != yaml_profile.digest()


def test_the_cost_cap_of_an_item(tmp_path):
    official = "protocol: openai_realtime\nmodel: gpt-realtime-2.1\n"
    plain = M.load_model_profile(write(tmp_path / "a.yaml", official))
    capped = M.load_model_profile(write(tmp_path / "b.yaml", official + "item_cost_cap_usd: 3\n"))
    assert plain.reports_cost and plain.platform_profile(WEB_PROFILE) is WEB_PROFILE
    assert WEB_PROFILE.budget.trial_cap_usd == 1.5 and capped.platform_profile(WEB_PROFILE).budget.trial_cap_usd == 3.0
    assert capped.public()["item_cost_cap_usd"] == 3.0 and capped.digest() != plain.digest()
    assert "item_cost_cap_usd" not in capped.fields  # the protocol does not see it
    own = "protocol: openai_realtime\nmodel: m\nendpoint: wss://voice.demo/v1\n"
    assert not M.load_model_profile(write(tmp_path / "c.yaml", own)).reports_cost
    for text, message in ((own + "item_cost_cap_usd: 3\n", "does not know its prices"),
                          (official + "item_cost_cap_usd: -1\n", "positive number")):
        with pytest.raises(M.ProfileError, match=message):
            M.load_model_profile(write(tmp_path / "d.yaml", text))


def test_the_key_is_read_from_the_variable_the_profile_names(tmp_path, monkeypatch):
    profile = M.load_model_profile(write(tmp_path / "m.yaml", "protocol: openai_realtime\nmodel: m\n"
                                         "endpoint: wss://voice.demo/v1\napi_key_env: DEMO_KEY\n"))
    assert M.credential(profile, {}) == ("DEMO_KEY", False, True)
    assert M.credential(profile, {"DEMO_KEY": KEY}) == ("DEMO_KEY", True, True)
    assert profile.create_session().key_env == "DEMO_KEY"
    default = M.load_model_profile(write(tmp_path / "d.yaml", "protocol: openai_realtime\nmodel: m\n"
                                         "endpoint: wss://voice.demo/v1\n"))
    variable, is_set, named = M.credential(default, {})
    assert variable and not is_set and not named



def test_every_protocol_reads_the_key_variable_the_profile_names(tmp_path, monkeypatch):
    """One rule for all sessions: ``key_env`` is the profile's ``api_key_env``, else the protocol's default."""
    examples = Path(__file__).resolve().parents[2] / "configs" / "examples"
    for protocol in M.registry.protocols():
        data = M.read_mapping(examples / f"{protocol}.yaml", "profile")
        default = M.registry.create_session({k: v for k, v in data.items() if k not in ("name", "api_key_env")})
        if protocol in ("cascade", "omni"):  # without auth: bearer no key is sent at all
            assert M.registry.create_session({k: v for k, v in data.items() if k not in (
                "name", "api_key_env", "auth")}).key_env is None
        assert default.key_env and default.key_env != "CUSTOM_KEY", protocol
        named = M.registry.create_session({**{k: v for k, v in data.items() if k != "name"},
                                           "api_key_env": "CUSTOM_KEY"})
        assert named.key_env == "CUSTOM_KEY", protocol
    with pytest.raises(M.ProfileError, match="no key is sent unless auth is bearer"):
        M.load_model_profile(write(tmp_path / "c.yaml", "protocol: cascade\nmodel: m\nendpoint: http://llm.demo/v1\n"
                                   "asr_url: http://speech.demo\napi_key_env: DEMO_KEY\n"))


def test_a_session_reports_the_missing_key_by_the_profiles_name(monkeypatch):
    monkeypatch.delenv("CUSTOM_KEY", raising=False)
    monkeypatch.setenv("XAI_API_KEY", KEY)
    session = M.registry.create_session({"protocol": "grok", "model": "m", "api_key_env": "CUSTOM_KEY"})
    with pytest.raises(SessionError, match="CUSTOM_KEY is not set") as caught:
        asyncio.run(session.start(None))
    assert caught.value.kind == "quota"


@pytest.mark.parametrize("text, message", [
    ("- a\n- b\n", "is a mapping"),
    ("protocol: [", "not valid YAML"),
    ("protocol: smoke_signals\nmodel: m\n", "set protocol to one of: .*openai_realtime"),
    ("protocol: openai_realtime\n", "'model' must be a non-empty string"),
    ("protocol: openai_realtime\nmodel: m\nurl: wss://x.demo\n", "invalid openai_realtime fields.*Optional"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: wss://x.demo\napi_key_env: sk-abc-123\n", "NAME of an environment"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: wss://x.demo\noptions: {output_voice: alto}\n", "top level"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: wss://x.demo\ntempo: fast\n", "invalid openai_realtime fields"),
    ("protocol: nemotron\nmodel: m\nendpoint: wss://x.demo\ngateway: wss://y.demo\n", "invalid nemotron fields"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: https://x.demo\n", "starts with https://.*write wss://"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: wss://x.demo/v1/realtime?model=m\n", "must not contain a query string"),
    ("protocol: gemini_live\nmodel: m\nendpoint: x.demo/ws\n", "must be a WebSocket address"),
    ("protocol: openai_realtime\nmodel: m\nendpoint: wss://x.demo\nheaders: {X-A: 5}\n", "headers must map"),
    ("protocol: openai_realtime\nmodel: some-model-without-endpoint\n", "supply the full wss endpoint"),
])
def test_profiles_that_are_refused(tmp_path, text, message):
    with pytest.raises(M.ProfileError, match=message):
        M.load_model_profile(write(tmp_path / "m.yaml", text))
    with pytest.raises(M.ProfileError, match="cannot read the model profile"):
        M.load_model_profile(tmp_path / "absent.yaml")


def test_example_profiles_load_and_point_at_placeholders():
    examples = Path(__file__).resolve().parents[2] / "configs" / "examples"
    known = M.registry.protocols()
    assert {path.stem for path in examples.glob("*.yaml")} == {*known, "judge"}  # one example per protocol
    loaded = 0
    for path in sorted(examples.glob("*.yaml")):
        data = M.read_mapping(path, "profile")
        if "protocol" not in data:
            judge = M.load_judge(str(path))
            assert judge.mode == "live" and judge.base_url.startswith("https://") and judge.api_key_env
            continue
        assert data["protocol"] == path.stem
        profile = M.load_model_profile(path)
        assert profile.warnings, path.name  # every example points at a placeholder host
        loaded += 1
    assert loaded >= 1 and (examples / "judge.yaml").is_file()


def test_judge_arguments(tmp_path, monkeypatch):
    assert M.load_judge(None).mode == "off" and M.load_judge("off").mode == "off"
    assert M.load_judge("cache").mode == "cache"
    path = write(tmp_path / "judge.yaml", "endpoint: https://judge.demo/v1/\nmodel: judge-model\n"
                                          "api_key_env: JUDGE_KEY\nexpect_response_model: judge-model\n")
    judge = M.load_judge(str(path))
    assert (judge.mode, judge.model, judge.base_url, judge.api_key_env) == (
        "live", "judge-model", "https://judge.demo/v1", "JUDGE_KEY")
    assert judge.expect_response_model == "judge-model"
    assert M.load_judge(str(write(tmp_path / "c.yaml", "endpoint: https://j.demo/v1\nmodel: m\nmode: cache\n"))).mode == "cache"
    adapted = M.load_judge(str(write(tmp_path / "a.yaml", "endpoint: https://j.demo/v1\nmodel: m\ntoken_limit_field: max_tokens\n"
                                                          "omit_request_fields: [temperature, reasoning_effort]\n")))
    assert adapted.adapt(scoring_judge.DECODING) == {"max_tokens": 1536, "response_format": {"type": "json_object"}}
    assert judge.adapt(scoring_judge.DECODING) == scoring_judge.DECODING
    with pytest.raises(M.ProfileError, match="omit_request_fields is a list"):
        M.load_judge(str(write(tmp_path / "e.yaml", "endpoint: https://j.demo\nmodel: m\nomit_request_fields: [messages]\n")))
    for bad, message in (("live", "path of a judge profile"), (str(tmp_path / "none.yaml"), "path of a judge profile"),
                         (str(write(tmp_path / "b.yaml", "endpoint: ftp://j.demo\nmodel: m\n")), "http\\(s\\) root"),
                         (str(write(tmp_path / "d.yaml", "endpoint: https://j.demo\nmodel: m\nmode: off\n")), "mode must be")):
        with pytest.raises(M.ProfileError, match=message):
            M.load_judge(bad)


# ------------------------------------------------------------------------------------------- probe
class ProbeSession:
    def __init__(self, error=None):
        self.error, self.config, self.closed = error, None, False

    async def start(self, config):
        self.config = config
        if self.error:
            raise self.error
        return SessionRecord(model="demo-voice", voice=None, endpoint="wss://voice.demo/v1", tools=("observe",))

    async def close(self):
        self.closed = True


def test_the_handshake_sends_no_benchmark_content(tmp_path):
    profile = M.load_model_profile(write(tmp_path / "m.yaml", "protocol: openai_realtime\nmodel: m\n"
                                                             "endpoint: wss://voice.demo/v1\n"))
    session = ProbeSession()
    result = asyncio.run(probe.handshake(profile, lambda: session))
    assert result == {"ok": True, "model": "demo-voice", "endpoint": "wss://voice.demo/v1", "tools": ["observe"]}
    assert session.closed and session.config.initial_observation is None
    assert session.config.instructions == probe.PROBE_INSTRUCTIONS and [t.name for t in session.config.tools] == ["observe"]
    for error, text in ((SessionError(f"bad key {KEY}", "quota", where="connect", status=401), "refused the credentials"),
                        (SessionError("slow", "rate_limit", where="connect", status=429), "rate limit"),
                        (SessionError("DEMO_KEY is not set", "quota", where="connect"), "DEMO_KEY is not set"),
                        (SessionError(f"closed {KEY}", "infra", where="setup"), "infra failure while trying to setup"),
                        (ConnectionRefusedError(61, f"refused {KEY}"), "the connection failed"),
                        (asyncio.TimeoutError(), "no answer in time")):
        session = ProbeSession(error)
        result = asyncio.run(probe.handshake(profile, lambda: session))
        assert result["ok"] is False and text in result["error"] and KEY not in result["error"] and session.closed


# ------------------------------------------------------------------------------------------- doctor
def docker(engine="29.1.0", compose="2.40.3", networks=("172.17.0.0/16",), pools=None, security=("name=seccomp",)):
    def run(args, env=None, capture=False):
        if args[:2] == ["docker", "version"]:
            if engine is None:
                raise subprocess.CalledProcessError(1, args)
            return engine + "\n"
        if args[:3] == ["docker", "compose", "version"]:
            if compose is None:
                raise subprocess.CalledProcessError(1, args)
            return compose + "\n"
        if args[:2] == ["docker", "info"] and "SecurityOptions" in args[-1]:
            return json.dumps(list(security)) + "\n"
        if args[:2] == ["docker", "info"]:
            return "/var/lib/docker\n" if "DockerRootDir" in args[-1] else json.dumps(pools) + "\n"
        if args[:3] == ["docker", "network", "ls"]:
            return "\n".join(f"n{i}" for i in range(len(networks))) + "\n"
        if args[:3] == ["docker", "network", "inspect"]:
            return json.dumps([{"IPAM": {"Config": [{"Subnet": s, "Gateway": s.split("/")[0]}]}} for s in networks])
        raise AssertionError(args)
    return run


def by_name(checks):
    return {c.name: c for c in checks}


def test_host_and_docker_checks():
    assert D.host_checks("Linux", "x86_64")[0].status == D.OK
    mac = D.host_checks("Darwin", "arm64")[0]
    assert mac.status == D.FAIL and "linux/amd64" in mac.fix
    assert [c.status for c in D.docker_checks(docker())] == [D.OK, D.OK]
    old = by_name(D.docker_checks(docker(compose="v2.20.1")))["compose"]
    assert old.status == D.FAIL and "2.24.4" in old.fix
    assert by_name(D.docker_checks(docker(compose=None)))["compose"].detail == "Docker Compose is not installed"
    rootless = by_name(D.docker_checks(docker(security=("name=seccomp,profile=builtin", "name=rootless"))))["docker"]
    assert rootless.status == D.FAIL and "rootless mode" in rootless.detail and "runs as root" in rootless.fix
    none = D.docker_checks(docker(engine=None))
    assert len(none) == 1 and none[0].status == D.FAIL
    old, = [c for c in D.docker_checks(docker(engine="27.5.1")) if c.name == "docker"]
    assert old.status == D.FAIL and "28 or newer" in old.fix and "Nextcloud" in old.fix


def test_disk_is_compared_with_what_is_still_to_be_stored(tmp_path):
    needs = D.disk_needs(None, tmp_path / "data", tmp_path / "env", False, False, docker())
    assert [n.what for n in needs] == ["dataset", "environment package", "images in Docker", "running applications"]
    assert 44e9 < sum(n.size for n in needs) < 46e9
    nearly, = D.disk_checks([D.host.DiskNeed("a", tmp_path / "x", 3e9), D.host.DiskNeed("b", tmp_path / "y", 2e9)],
                            lambda path: SimpleNamespace(free=4.9e9))
    assert nearly.status == D.FAIL and "about 5 GB (a 3.0, b 2.0)" in nearly.detail
    assert D.disk_checks([D.host.DiskNeed("a", tmp_path, 3e9)], lambda path: SimpleNamespace(free=4e9))[0].status == D.OK
    # with a package, the recorded sizes of the images Docker does not have yet
    ids = {name: ["sha256:" + c * 64] * 2 for name, c in (("A", "a"), ("B", "b"))}
    (tmp_path / "BUILD.json").write_text(json.dumps({"images": {n: {"id": p[1], "size": 2_000_000_000} for n, p in ids.items()}}))
    package = SimpleNamespace(root=tmp_path, images=ids)
    assert D.host.images_to_load(package, lambda args, capture: "") == 4e9
    assert D.host.images_to_load(package, lambda args, capture: ids["A"][1]) == 2e9
    assert D.host.images_to_load(package, lambda args, capture: "\n".join(p[1] for p in ids.values())) == 0
    (tmp_path / "BUILD.json").unlink()
    assert D.host.images_to_load(package, lambda args, capture: "") == D.host.IMAGES_BYTES


def test_memory_and_networks():
    assert D.memory_check(35, 8 * 10**9).status == D.WARN and "estimated" in D.memory_check(35, 8 * 10**9).detail
    assert D.memory_check(35, 32 * 10**9).status == D.OK
    free = by_name(D.network_checks(None, None, None, docker()))["networks"]
    assert free.status == D.OK
    crowded = tuple(f"172.{n}.0.0/16" for n in range(17, 32))
    full = by_name(D.network_checks(None, None, None, docker(networks=crowded)))["networks"]
    assert full.status == D.FAIL and "16 more networks" in full.detail and "--subnet" in full.fix
    wide = docker(networks=crowded, pools=[{"Base": "10.128.0.0/9", "Size": 24}])
    assert by_name(D.network_checks(None, None, None, wide))["networks"].status == D.OK

    def own(subnet):
        return by_name(D.network_checks(None, None, ipaddress.IPv4Network(subnet), docker()))["networks"]

    assert own("10.200.0.0/22").status == D.OK
    assert "too small" in own("10.200.0.0/24").detail and "overlaps" in own("172.17.4.0/22").detail


def test_the_judge_is_checked_without_benchmark_content(tmp_path, monkeypatch):
    path = str(write(tmp_path / "judge.yaml", "endpoint: https://judge.demo/v1\nmodel: judge-model\napi_key_env: JUDGE_KEY\n"
                                              "expect_response_model: judge-model\n"))
    monkeypatch.delenv("JUDGE_KEY", raising=False)
    unchecked = D.judge_check(None)
    assert unchecked.status == D.WARN and unchecked.detail == "not checked"
    assert "Unanswered judge questions leave the report incomplete" in unchecked.fix
    missing = D.judge_check(path)
    assert missing.status == D.FAIL and "export JUDGE_KEY=" in missing.fix
    monkeypatch.setenv("JUDGE_KEY", KEY)
    asked = []

    def answers(content='{"ok": true}', model="judge-model"):
        def post(config, body):
            asked.append(body)
            return {"model": model, "choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        monkeypatch.setattr(scoring_judge, "post", post)

    def fails(error):
        def post(config, body):
            raise error
        monkeypatch.setattr(scoring_judge, "post", post)

    answers()
    assert D.judge_check(path).status == D.OK
    assert asked[0]["messages"] == judge_checks.PROBE_MESSAGES
    assert {k: v for k, v in asked[0].items() if k in scoring_judge.DECODING} == scoring_judge.DECODING
    assert "names the model 'other'" in (answers(model="other") or D.judge_check(path)).detail
    assert "bare JSON" in (answers(content="```json {}```") or D.judge_check(path)).detail

    def http(code, text=""):
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(text.encode()))

    assert "refused the key" in (fails(http(401)) or D.judge_check(path)).detail
    refused = fails(http(400, json.dumps({"error": {"message": f"unknown field reasoning_effort {KEY}"}}))) or D.judge_check(path)
    assert "unknown field reasoning_effort" in refused.detail and KEY not in refused.detail
    assert "omit_request_fields" in refused.fix
    assert "cannot be reached" in (fails(urllib.error.URLError("refused")) or D.judge_check(path)).detail
    asked.clear()
    assert D.judge_check(path, probe=False).status == D.OK and asked == []
    with pytest.raises(UserError, match="cannot be reached(.|\n)*--no-probe"):
        judge_checks.require(M.load_judge(path))
    judge_checks.require(M.load_judge(path), contact=False)
    judge_checks.require(M.load_judge("off"))


def test_dataset_checks(tmp_path):
    missing = D.dataset_checks("web", str(tmp_path / "none"))[0]
    assert missing.status == D.FAIL and "duplexcua fetch" in missing.fix
    data = write_dataset(tmp_path / "data", [card("demo-01-control")])
    checks = by_name(D.dataset_checks("web", str(data)))
    assert checks["dataset"].status == D.WARN and checks["subsets"].status == D.WARN
    (data / "tasks/web/subsets.json").write_text(json.dumps({"quickstart": ["demo-01-control"]}))
    (data / DATASET_RECORD).write_text(json.dumps({"revision": "v1.0", "commit": "0123abcd4567", "verified": True}))
    checks = D.dataset_checks("web", str(data), "v1.0")
    assert [c.status for c in checks] == [D.OK] and "revision v1.0 (0123abcd4567), verified" in checks[0].detail
    assert D.dataset_checks("web", str(data), "0123abcd4567")[0].status == D.OK
    wrong = D.dataset_checks("web", str(data), "v2.0")[0]
    assert wrong.status == D.FAIL and "duplexcua fetch --revision v2.0" in wrong.fix


def test_model_checks(tmp_path, monkeypatch):
    bad = D.model_checks(str(write(tmp_path / "bad.yaml", "protocol: nothing\nmodel: m\n")))
    assert [c.status for c in bad] == [D.FAIL] and "docs/models.md" in bad[0].fix
    path = str(write(tmp_path / "m.yaml", "protocol: openai_realtime\nmodel: m\nendpoint: wss://voice.demo/v1\n"
                                          "api_key_env: DEMO_KEY\n"))
    monkeypatch.delenv("DEMO_KEY", raising=False)
    no_key = by_name(D.model_checks(path))
    assert no_key["model key"].status == D.FAIL and "export DEMO_KEY=" in no_key["model key"].fix
    assert "model endpoint" not in no_key  # nothing is contacted without the key
    monkeypatch.setenv("DEMO_KEY", KEY)

    async def accepted(profile):
        return {"ok": True, "model": "m", "endpoint": "wss://voice.demo/v1", "tools": ["observe"]}

    async def refused(profile):
        return {"ok": False, "error": "the server refused the credentials"}

    assert by_name(D.model_checks(path, handshake=accepted))["model endpoint"].status == D.OK
    assert by_name(D.model_checks(path, handshake=refused))["model endpoint"].status == D.FAIL
    assert "model endpoint" not in by_name(D.model_checks(path, probe=False))
    placeholder = str(write(tmp_path / "p.yaml", "protocol: openai_realtime\nmodel: m\n"
                                                 "endpoint: wss://your-server.example/v1\napi_key_env: DEMO_KEY\n"))
    checks = D.model_checks(placeholder, handshake=refused)
    assert checks[-1].status == D.WARN and "not contacted" in checks[-1].detail


def test_doctor_reports_every_area(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DUPLEXCUA_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("DUPLEXCUA_WEB_CHROME", str(tmp_path / "no-chrome"))
    data = write_dataset(tmp_path / "data", [card("demo-01-control")])
    checks = D.doctor("web", data=str(data), run=docker(), probe=False)
    names = [c.name for c in checks]
    for name in ("python", "host", "docker", "compose", "disk", "memory", "networks", "judge", "dataset", "environment", "deployment", "browser",
                 "browser tools", "model profile"):
        assert name in names
    found = by_name(checks)
    assert found["environment"].status == D.FAIL and found["environment"].fix == "Get it with: duplexcua env pull web"
    assert found["browser"].status == D.FAIL and "DUPLEXCUA_WEB_CHROME" in found["browser"].fix
    text = D.format_checks(checks)
    assert "-> Get it with: duplexcua env pull web" in text and "Fix the failures before running." in text
    assert main(["doctor", "--suite", "macos", "--data", str(data)]) == 1
    mac = capsys.readouterr().out
    assert "no macos items" in mac and "Fix the failures before running." in mac
    assert main(["doctor", "--protocols"]) == 0 and "openai_realtime" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------- the command line
def test_help_texts_and_exit_statuses(capsys, monkeypatch):
    parser = build_parser()
    commands = parser._subparsers._group_actions[0].choices
    assert sorted(commands) == ["doctor", "env", "fetch", "merge", "report", "run", "score", "tasks"]
    for name in commands:
        with pytest.raises(SystemExit) as stop:
            main([name, "--help"])
        assert stop.value.code == 0 and name in capsys.readouterr().out
    run_help = commands["run"].format_help()
    assert "image" not in run_help.replace("--local-image", "") or "observation" not in run_help  # no screenshot modes
    assert "--obs" not in run_help and "quickstart" in run_help and "--resume" in run_help
    assert "no attempts left" in " ".join(run_help.split())
    assert main([]) == 2 and "Typical order" in capsys.readouterr().out
    assert main(["--version"]) == 0 and capsys.readouterr().out.startswith("duplexcua ")

    def broken(args):
        raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules["duplexcua.cli.main"].COMMANDS, "fetch", broken)
    assert main(["fetch"]) == 70
    err = capsys.readouterr().err
    assert "internal error: RuntimeError: boom" in err and "Traceback" not in err
    assert main(["--debug", "fetch"]) == 70 and "Traceback" in capsys.readouterr().err

    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setitem(sys.modules["duplexcua.cli.main"].COMMANDS, "run", interrupted)
    assert main(["run", "--model", "m", "--tasks", "all"]) == 130 and "--resume" in capsys.readouterr().err


def test_the_console_script_is_installed():
    done = subprocess.run([sys.executable, "-m", "duplexcua.cli", "--help"], capture_output=True, text=True)
    assert done.returncode == 0 and "duplexcua fetch" in done.stdout


def test_verbose_doctor_shows_what_the_server_answered_without_the_key(tmp_path, monkeypatch):
    """A refused handshake is explained in the benchmark's words; --verbose adds the server's own, key masked."""
    from aiohttp import web

    key = "sk-secret-0123456789"

    async def refuse(request):
        said = request.headers["Authorization"].split()[-1]
        return web.json_response({"error": {"message": f"model {request.query['model']} not served for key {said}", "code": "busy"}},
                                 status=400)

    async def run(verbose):
        app = web.Application()
        app.router.add_get("/v1/realtime", refuse)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        path = tmp_path / "model.yaml"
        path.write_text(f"name: m\nprotocol: openai_realtime\nmodel: some-model-id\n"
                        f"endpoint: ws://127.0.0.1:{port}/v1/realtime\napi_key_env: REFUSED_KEY\n")
        try:
            return await probe.handshake(M.load_model_profile(str(path)), verbose=verbose)
        finally:
            await runner.cleanup()

    monkeypatch.setenv("REFUSED_KEY", key)
    quiet = asyncio.run(run(False))
    assert quiet == {"ok": False, "refused": True, "error": quiet["error"]} and "HTTP 400" in quiet["error"]
    loud = asyncio.run(run(True))
    assert loud["error"] == quiet["error"]
    assert loud["server_text"].startswith("the server said: ") and key not in loud["server_text"]
    assert "model some-model-id not served for key ***" in loud["server_text"]

    path = str(tmp_path / "model.yaml")

    async def as_quiet(profile):
        return quiet

    async def as_loud(profile, verbose):
        return loud

    told = D.model_checks(path, handshake=as_quiet)[-1]
    assert "the server said" not in told.detail and "--verbose" in told.fix
    shown = D.model_checks(path, handshake=as_loud, verbose=True)[-1]
    assert "the server said: " in shown.detail and "--verbose" not in shown.fix


def test_doctor_without_a_suite_checks_only_the_profiles_it_was_given(tmp_path, monkeypatch):
    """`doctor --judge judge.yaml` on a Mac must not fail on the Docker checks of the Web suite."""
    monkeypatch.setenv("DEMO_KEY", KEY)
    model = str(write(tmp_path / "m.yaml", "protocol: openai_realtime\nmodel: some-model\n"
                                           "endpoint: wss://voice.demo/v1/realtime\napi_key_env: DEMO_KEY\n"))

    async def accepted(profile):
        return {"ok": True, "model": "some-model", "endpoint": "wss://voice.demo/v1/realtime?model=some-model",
                "tools": ["observe"]}

    def no_docker(*args, **kwargs):
        raise AssertionError("the host was checked")

    only_model = D.doctor(None, model=model, handshake=accepted, run=no_docker)
    assert [c.name for c in only_model] == ["model profile", "model key", "model endpoint"]
    # the address is shown as the profile gives it, without the query the session adds
    assert only_model[-1].detail == "session configured at wss://voice.demo/v1/realtime (model some-model)"
    # a server that accepts the connection and then rejects the key: --verbose shows its words, without the key
    class Rejecting:
        async def start(self, config):
            raise SessionError(f"setup error: Incorrect API key provided: {KEY}", "quota", where="setup")

        async def close(self):
            pass

    profile = M.load_model_profile(model)
    quiet = asyncio.run(probe.handshake(profile, Rejecting))
    assert quiet["refused"] and "server_text" not in quiet
    loud = asyncio.run(probe.handshake(profile, Rejecting, verbose=True))
    assert loud["server_text"] == "details: setup error: Incorrect API key provided: ***"
    only_judge = D.doctor(None, judge="off", probe=False, run=no_docker)
    assert [c.name for c in only_judge] == ["judge"]
    assert build_parser().parse_args(["doctor", "--judge", "j.yaml"]).suite is None
