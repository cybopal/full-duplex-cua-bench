"""Application locks, the reset through the environment service and the deployment arithmetic, against a control service and
applications invented for the test (served on the loopback interface)."""
import asyncio
import fcntl
import ipaddress
import stat
from pathlib import Path

import pytest
from aiohttp import web

from duplexcua.envs.web import deployment as D
from duplexcua.envs.web import provider as P
from duplexcua.envs.web.image_names import SERVICE_TOKEN_HEADER
from duplexcua.envs.web.reset_plans import RESET_PLANS, AppEndpoint, Http, Ready, ResetPlan

REPO = Path(__file__).resolve().parents[3]
TOKEN = "s3cret"
DIGEST = "d" * 64


def locked(path):
    """Whether another holder has the lock file."""
    with open(path, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def test_locks_are_taken_in_name_order_and_exclude(tmp_path):
    locks = P.AppLocks(tmp_path / "locks", ["notes", "board", "notes"])
    assert [p.name for p in locks.paths()] == ["board.lock", "notes.lock"]

    async def go():
        await locks.acquire()
        assert all(locked(p) for p in locks.paths())
        other = P.AppLocks(tmp_path / "locks", ["notes"])
        waiting = asyncio.ensure_future(other.acquire())
        await asyncio.sleep(0.1)
        assert not waiting.done()
        locks.release()
        await asyncio.wait_for(waiting, 2)
        assert locked(tmp_path / "locks" / "notes.lock") and not locked(tmp_path / "locks" / "board.lock")
        other.release()

    asyncio.run(go())
    assert not any(locked(p) for p in locks.paths())


class World:
    """An environment service and an application on one loopback server."""

    def __init__(self, reset_failures=0, ready_after=0, token=TOKEN, status=None, outputs=None, env_api="1",
                 service_ready_after=0):
        self.reset_failures, self.ready_after, self.token = reset_failures, ready_after, token
        self.status = {"env_api": "1", "service_digest": DIGEST, "ready": True, "running": True, "seed": "seed-1",
                       **(status or {})}
        self.outputs, self.env_api, self.service_ready_after = outputs or {}, env_api, service_ready_after
        self.log = []
        self.params = {}
        self.polls = 0

    def allowed(self, request):
        return not self.token or request.headers.get(SERVICE_TOKEN_HEADER) == self.token

    async def reset(self, request):
        self.log.append("reset " + request.match_info["app"])
        if not self.allowed(request):
            return web.json_response({"error": "bad token"}, status=403)
        if self.reset_failures:
            self.reset_failures -= 1
            return web.json_response({"error": "RuntimeError: directory not empty"}, status=500)
        self.polls = 0
        self.params[request.match_info["app"]] = (await request.json())["params"]
        return web.json_response({"env_api": self.env_api, "reset_s": 0.1, "outputs": self.outputs})

    async def get_status(self, request):
        self.log.append("status " + request.match_info["app"])
        ready = self.status["ready"] and self.log.count("status " + request.match_info["app"]) > self.service_ready_after
        return web.json_response({**self.status, "ready": ready})

    async def ready(self, request):
        self.polls += 1
        self.log.append(f"ready {request.match_info['app']}")
        if self.polls <= self.ready_after:
            return web.Response(status=503)
        return web.json_response({"site": "Notebook", "version": "1"})

    async def moved(self, request):
        return web.Response(status=302, headers={"Location": "/elsewhere"})

    async def serve(self):
        app = web.Application()
        app.add_routes([web.post("/control/{app}/reset", self.reset), web.get("/control/{app}/status", self.get_status),
                        web.get("/{app}/ready", self.ready), web.get("/{app}/moved", self.moved)])
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.origin = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]
        return runner

    def endpoint(self, app, **fields):
        return AppEndpoint(app, f"{self.origin}/{app}", f"{self.origin}/control/{app}", **fields)


PLAN = ResetPlan((Ready(2, 0.01, (Http("/ready", contains='"site": "{site_name}"'),)),))
PLANS = {"notes": PLAN, "board": PLAN}
PARAMS = {"site_name": "Notebook"}


def lease(world, tmp_path, apps, plans=PLANS, token=TOKEN, fields=None, **options):
    async def go():
        runner = await world.serve()
        try:
            endpoints = {app: world.endpoint(app, **(fields or {"params": PARAMS})) for app in plans}
            provider = P.ControlServiceProvider(endpoints, tmp_path, token=token, plans=plans, **options)
            held = await provider.lease(apps)
            paths = held.locks.paths()
            during = [locked(p) for p in paths]
            await held.release()
            return held, during, [locked(p) for p in paths]
        finally:
            await runner.cleanup()
    return asyncio.run(go())


def test_lease_resets_in_the_given_order_and_holds_the_locks(tmp_path):
    world = World()
    held, during, after = lease(world, tmp_path, ["notes", "board"], expected_env_api="1",
                                expected_service_digest=DIGEST)
    assert world.log == ["reset notes", "status notes", "ready notes", "reset board", "status board", "ready board"]
    assert world.params == {app: {"public_url": f"{world.origin}/{app}"} for app in ("notes", "board")}
    assert [p.name for p in held.locks.paths()] == ["board.lock", "notes.lock"]
    assert held.locks.directory == tmp_path / "scratch" / "locks"
    assert during == [True, True] and after == [False, False]
    assert (held.env_api, held.service_digest) == ("1", DIGEST) and held.status["notes"]["seed"] == "seed-1"


@pytest.mark.parametrize("world, options, message", [
    (dict(env_api=None), {}, r"interface version None; this version of duplexcua supports 1"),
    (dict(env_api="7"), {}, r"interface version '7'"),
    (dict(env_api="7"), {"expected_env_api": "1"}, r"declares interface version '1' but the running image reports '7'"),
    (dict(status={"service_digest": "e" * 64}), {"expected_service_digest": DIGEST},
     r"built from another version of the environment service"),
])
def test_an_image_with_another_interface_or_service_is_refused_at_once(tmp_path, world, options, message):
    world = World(**world)
    with pytest.raises(P.EnvApiMismatch, match=message):
        lease(world, tmp_path, ["notes"], **options)
    assert world.log.count("reset notes") == 1  # not retried
    assert not locked(tmp_path / "scratch" / "locks" / "notes.lock")


def test_parameters_go_with_the_reset_and_outputs_are_stored_privately(tmp_path):
    plan = ResetPlan((), params=("user",), outputs={"api_token": "scratch/notes/user.token"})
    fields = {"params": {"user": "u@example.test"}}
    world = World(outputs={"api_token": "aaa.bbb", "other": "ignored"})
    lease(world, tmp_path, ["notes"], plans={"notes": plan}, fields=fields)
    assert world.params["notes"]["user"] == "u@example.test"
    path = tmp_path / "scratch/notes/user.token"
    assert path.read_text() == "aaa.bbb\n" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [f.name for f in path.parent.iterdir()] == ["user.token"]


def test_a_reset_without_a_promised_output_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.0)
    plan = ResetPlan((), outputs={"api_token": "scratch/notes/user.token"})
    with pytest.raises(P.ProviderError, match="the reset did not return 'api_token'"):
        lease(World(), tmp_path, ["notes"], plans={"notes": plan})
    with pytest.raises(P.ProviderError, match="set DUPLEXCUA_WEB_NOTES_USER"):
        lease(World(), tmp_path, ["notes"], plans={"notes": ResetPlan((), params=("user",))})


def test_the_service_may_need_time_after_the_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "SERVICE_POLL_S", 0.0)
    world = World(service_ready_after=2)
    lease(world, tmp_path, ["notes"])
    assert world.log == ["reset notes"] + ["status notes"] * 3 + ["ready notes"]
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.0)
    monkeypatch.setattr(P, "SERVICE_READY_TIMEOUT_S", 0.0)
    with pytest.raises(P.ProviderError, match="notes: its environment service reports not ready"):
        lease(World(status={"ready": False}), tmp_path, ["notes"])


def test_reset_is_retried_and_waits_for_the_application(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.01)
    world = World(reset_failures=2, ready_after=3)
    lease(world, tmp_path, ["notes"])
    assert world.log == ["reset notes"] * 3 + ["status notes"] + ["ready notes"] * 4


def test_reset_fails_after_three_tries_and_releases_the_locks(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.01)
    world = World(reset_failures=5)
    with pytest.raises(P.ProviderError, match=r"reset of notes failed 3 times: \[control\] POST .* HTTP 500: "
                                             r'\{"error": "RuntimeError: directory not empty"\}'):
        lease(world, tmp_path, ["notes", "board"])
    assert world.log == ["reset notes"] * 3
    assert not any(locked(tmp_path / "scratch" / "locks" / name) for name in ("notes.lock", "board.lock"))


def test_wrong_token_and_application_that_never_gets_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.0)
    with pytest.raises(P.ProviderError, match="HTTP 403"):
        lease(World(), tmp_path, ["notes"], token="other")
    lease(World(token=None), tmp_path, ["notes"], token=None)
    slow = ResetPlan((Ready(0.05, 0.01, (Http("/ready"),)),))
    with pytest.raises(P.ProviderError, match=r"notes: GET /ready not ready after 0.05 s"):
        lease(World(ready_after=10 ** 6), tmp_path, ["notes"], plans={"notes": slow})


def test_http_probe_statuses(tmp_path):
    any_below_400 = ResetPlan((Ready(0.05, 0.01, (Http("/moved"),)),))
    only_200 = ResetPlan((Ready(0.05, 0.01, (Http("/moved", ok=frozenset({200})),)),))
    lease(World(), tmp_path, ["notes"], plans={"notes": any_below_400})
    with pytest.raises(P.ProviderError):
        lease(World(), tmp_path, ["notes"], plans={"notes": only_200})


def test_http_probe_on_another_port(tmp_path):
    world = World()

    async def go():
        runner = await world.serve()
        try:
            port = world.origin.rsplit(":", 1)[1]
            endpoint = AppEndpoint("notes", "http://127.0.0.1:9", world.origin + "/control/notes", params={"side": port})
            plan = ResetPlan((Ready(1, 0.01, (Http("/notes/ready", port="side"),)),))
            provider = P.ControlServiceProvider({"notes": endpoint}, tmp_path, token=TOKEN, plans={"notes": plan})
            await (await provider.lease(["notes"])).release()
        finally:
            await runner.cleanup()

    asyncio.run(go())
    assert world.log == ["reset notes", "status notes", "ready notes"]


def test_configuration_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "RESET_RETRY_S", 0.0)
    provider = P.ControlServiceProvider({"notes": AppEndpoint("notes", "http://x", "http://y")}, tmp_path, plans={})
    with pytest.raises(P.ProviderError, match="no endpoint for application 'board'"):
        asyncio.run(provider.lease(["board"]))
    with pytest.raises(P.ProviderError, match="no reset plan for application 'notes'"):
        asyncio.run(provider.lease(["notes"]))
    with pytest.raises(P.ProviderError, match="set DUPLEXCUA_WEB_NOTES_SITE_NAME"):
        lease(World(), tmp_path, ["notes"], fields={"project": None})


def test_every_application_has_a_plan():
    assert sorted(RESET_PLANS) == ["answer", "dining", "finance", "gitea", "mail", "mastodon", "mattermost",
                                   "moodle", "navidrome", "news", "nextcloud", "openwebui", "peertube", "shop",
                                   "travel"]
    assert {app: (plan.params, dict(plan.outputs)) for app, plan in RESET_PLANS.items() if plan.params} == {
        "finance": (("token_user",), {"api_token": "scratch/finance/jordan.token"}),
        "nextcloud": (("user_password",), {"app_passwords": "scratch/nextcloud/app_passwords.json"})}
    assert RESET_PLANS["mail"].control_timeout_s == 120
    assert [(s.timeout_s, s.poll_s) for s in RESET_PLANS["moodle"].steps] == [(300, 0.3)]


def test_endpoints_and_environment_round_trip(tmp_path):
    endpoints = {"notes": AppEndpoint("notes", "http://10.0.0.1:26100", "http://10.0.0.1:26102", "run-notes",
                                      {"site_name": "Notebook"}),
                 "board": AppEndpoint("board", "http://10.0.0.1:26110", "http://10.0.0.1:26112")}
    env = P.endpoint_environment(endpoints, TOKEN)
    assert env == {"DUPLEXCUA_WEB_CONTROL_TOKEN": TOKEN, "DUPLEXCUA_WEB_NOTES_URL": "http://10.0.0.1:26100",
                   "DUPLEXCUA_WEB_NOTES_CONTROL_URL": "http://10.0.0.1:26102",
                   "DUPLEXCUA_WEB_NOTES_PROJECT": "run-notes", "DUPLEXCUA_WEB_NOTES_SITE_NAME": "Notebook",
                   "DUPLEXCUA_WEB_BOARD_URL": "http://10.0.0.1:26110",
                   "DUPLEXCUA_WEB_BOARD_CONTROL_URL": "http://10.0.0.1:26112"}
    assert P.endpoints_from_env(["notes", "board"], env) == endpoints
    with pytest.raises(P.ProviderError, match="DUPLEXCUA_WEB_WIKI_URL and DUPLEXCUA_WEB_WIKI_CONTROL_URL"):
        P.endpoints_from_env(["wiki"], env)
    with pytest.raises(P.ProviderError, match="DUPLEXCUA_WEB_WORK_DIR"):
        P.ControlServiceProvider.from_env(["notes"], env)
    provider = P.ControlServiceProvider.from_env(
        ["notes"], {**env, "DUPLEXCUA_WEB_WORK_DIR": str(tmp_path), "DUPLEXCUA_WEB_CONTROL_TIMEOUT": "30"})
    assert (provider.token, provider.control_timeout_s, provider.lock_dir) == (TOKEN, 30.0, tmp_path / "scratch/locks")
    assert provider.endpoints == {"notes": endpoints["notes"]}


# ---------------------------------------------------------------- deployment

CONFIG = {"services": {"web": {"ports": [{"published": "26110", "target": 80}, {"published": 26112, "target": 8877}],
                               "volumes": [{"type": "volume"}]},
                       "db": {}},
          "networks": {"default": {}, "edge": {}}}


def test_network_override():
    text = D.network_override(CONFIG, "10.0.0.1", 26110, ipaddress.IPv4Network("10.9.0.32/27"))
    assert text == ('services:\n  web:\n    ports: !override\n'
                    '      - "127.0.0.1:26110:80"\n      - "10.0.0.1:26110:80"\n'
                    '      - "127.0.0.1:26112:8877"\n      - "10.0.0.1:26112:8877"\n'
                    'networks:\n  default:\n    ipam:\n      config:\n        - subnet: 10.9.0.32/28\n'
                    '  edge:\n    ipam:\n      config:\n        - subnet: 10.9.0.48/28\n')
    with pytest.raises(RuntimeError, match="unexpected port 26110"):
        D.network_override(CONFIG, "10.0.0.1", 26100, None)
    bind = {"services": {"web": {"volumes": [{"type": "bind"}]}}, "networks": {}}
    with pytest.raises(RuntimeError, match="host bind mount"):
        D.network_override(bind, "10.0.0.1", 26100, None)


def test_ports_endpoints_and_argument_checks(tmp_path):
    deployment = D.ComposeDeployment(tmp_path, ["gitea", "mail", "openwebui"], {}, base_port=30000,
                                     params={"gitea": {"note": "x"}})
    assert [deployment.port(app) for app in deployment.apps] == [30000, 30010, 30020]
    gitea = deployment.endpoint("gitea", "p1", "10.0.0.1")
    assert (gitea.url, gitea.control_url, gitea.project) == ("http://10.0.0.1:30000", "http://10.0.0.1:30002", "p1")
    assert gitea.params == {"port": "30000", "http_port": "30000", "db_port": "30001", "control_port": "30002",
                            "host": "10.0.0.1", "domain": "10.0.0.1:30000", "site_url": "http://10.0.0.1:30000",
                            "root_url": "http://10.0.0.1:30000/", "note": "x"}
    assert deployment.endpoint("mail", "p2", "10.0.0.1").params["imap_port"] == "30015"
    assert deployment.endpoint("openwebui", "p3", "10.0.0.1").params["mock_port"] == "30023"
    env = D.Deployed({"gitea": gitea}, "tok", "10.0.0.1").environment()
    assert env["DUPLEXCUA_WEB_APP_HOST"] == "10.0.0.1" and env["DUPLEXCUA_WEB_CONTROL_TOKEN"] == "tok"
    assert (env["DUPLEXCUA_WEB_GITEA_URL"], env["DUPLEXCUA_WEB_GITEA_PORT"]) == ("http://10.0.0.1:30000", "30000")
    assert P.endpoints_from_env(["gitea"], env) == {"gitea": gitea}
    for base_port in (80, 65530):
        with pytest.raises(ValueError, match="invalid port range"):
            D.ComposeDeployment(tmp_path, ["gitea"], {}, base_port=base_port)
    D.ComposeDeployment(tmp_path, ["a", "b"], {}, subnet=ipaddress.IPv4Network("10.9.0.0/26"))
    with pytest.raises(ValueError, match="at least one /27"):
        D.ComposeDeployment(tmp_path, ["a", "b", "c"], {}, subnet=ipaddress.IPv4Network("10.9.0.0/26"))


def test_inventory(tmp_path, monkeypatch):
    for app, images in {"notes": ["NOTES", "NOTES_DB"], "board": ["BOARD"]}.items():
        path = D.compose_path(tmp_path, app)
        path.parent.mkdir(parents=True)
        path.write_text("services:\n" + "".join(
            f"  s{i}:\n    image: ${{DUPLEXCUA_IMAGE_{name}:-local-{name.lower()}:dev}}\n" for i, name in enumerate(images)))
    with pytest.raises(ValueError, match="review changes"):
        D.inventory(tmp_path)
    monkeypatch.setattr(D, "COMPOSE_FILE_COUNT", 2)
    monkeypatch.setattr(D, "IMAGE_VARIABLE_COUNT", 3)
    assert D.inventory(tmp_path) == {"notes": {"DUPLEXCUA_IMAGE_NOTES", "DUPLEXCUA_IMAGE_NOTES_DB"},
                                     "board": {"DUPLEXCUA_IMAGE_BOARD"}}
    D.compose_path(tmp_path, "board").write_text("services:\n  s:\n    image: nginx:latest\n")
    with pytest.raises(ValueError, match="unrecognized image reference"):
        D.inventory(tmp_path)


def test_started_images_must_report_the_package_s_interface_and_service():
    good = {"env_api": "1", "service_digest": DIGEST}
    D.check_service("notes", good, "1", DIGEST)
    D.check_service("notes", None, "1", DIGEST)  # a caller that did not ask the service
    for status, message in ((dict(good, env_api="2"), "reports interface version '2'"),
                            ({"ready": True}, "reports interface version None"),
                            (dict(good, service_digest="e" * 64), "another version of the environment service")):
        with pytest.raises(P.EnvApiMismatch, match=message):
            D.check_service("notes", status, "1", DIGEST)
