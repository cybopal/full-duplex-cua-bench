"""Bring the application images up with Docker Compose, and down again.

Each application gets its own compose project, a block of ten host ports and, optionally, its own network
range. Services are published on the loopback address and on the Docker bridge gateway only, never on all
interfaces. Needs a Linux Docker host with Docker Compose 2.24.4 or newer.

A deployment either lives for one ``with`` block (:class:`ComposeDeployment` as a context manager) or is
started with :meth:`ComposeDeployment.up`, described by a :class:`Deployed` record that can be stored
(:meth:`Deployed.to_json`), and taken down later, possibly by another process, with :func:`take_down`.
Every ``docker`` command goes through one function, ``run``, which tests replace.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from duplexcua.envs.web.image_names import SERVICE_TOKEN_HEADER
from duplexcua.envs.web.provider import (APP_HOST_ENV, ENDPOINT_FIELDS, SUPPORTED_ENV_API,
                                         EnvApiMismatch, endpoint_environment)
from duplexcua.envs.web.reset_plans import AppEndpoint

# Names the compose files of the environment package read.
COMPOSE_PREFIX = "DUPLEXCUA_ENV_"  # per-application variables: <prefix><APP>_PORT, ..._PROJECT, ...
IMAGE_PREFIX = "DUPLEXCUA_IMAGE_"  # image variables: <prefix><NAME>
CONTROL_TOKEN_VARIABLE = COMPOSE_PREFIX + "TOKEN"  # the token of the environment services
IMAGE_VARIABLE = re.compile(r"image: \$\{(" + IMAGE_PREFIX + r"\w+):-[\w-]+:dev\}")
COMPOSE_LAYOUT = "{app}/docker-compose.yml"  # below the compose directory
COMPOSE_FILE_COUNT = 15  # the image inventory this code was reviewed against
IMAGE_VARIABLE_COUNT = 33

BASE_PORT = 26100
PORT_BLOCK = 10  # host ports per application
DB_PORT_OFFSET = 1
CONTROL_PORT_OFFSET = 2
EXTRA_PORTS = {"mail": {"SMTP_PORT": 3, "SUBMISSION_PORT": 4, "IMAP_PORT": 5, "SIEVE_PORT": 6},
               "openwebui": {"MOCK_PORT": 3}}
ROOT_URL_SLASH = ("gitea",)  # applications whose root URL setting ends with a slash
APP_NETWORK_PREFIX = 27  # one network range of this size per application
SERVICE_NETWORK_PREFIX = 28
PROJECT_PREFIX = "duplexcua-run-"
LOOPBACK = "127.0.0.1"

COMMAND_TIMEOUT_S = 300
CONTROL_READY_TIMEOUT_S = 180
CONTROL_POLL_S = 1.0
CONTROL_REQUEST_TIMEOUT_S = 3
DOWN_TIMEOUT_S = 5
ISOLATED_APP = "nextcloud"  # runs on an internal network behind a relay
ISOLATED_MIN_ENGINE = 28
ISOLATED_BACKENDS = frozenset({"app", "db", "redis"})
ISOLATED_RELAY = "ingress"


def compose_path(compose_dir: str | Path, app: str) -> Path:
    return Path(compose_dir) / COMPOSE_LAYOUT.format(app=app)


def compose_images(path: Path) -> set[str]:
    """The image variables one compose file uses. Raises ``ValueError`` when it names an image another way."""
    names = set()
    for line in path.read_text().splitlines():
        if line.strip().startswith("image:"):
            match = IMAGE_VARIABLE.fullmatch(line.strip())
            if not match:
                raise ValueError(f"unrecognized image reference in {path}")
            names.add(match[1])
    return names


def inventory(compose_dir: str | Path) -> dict[str, set[str]]:
    """The image variables each application's compose file uses. Raises ``ValueError`` when a compose file
    names an image another way, or when the set of files and variables is not the reviewed one."""
    apps: dict[str, set[str]] = {}
    files = sorted(Path(compose_dir).glob(COMPOSE_LAYOUT.format(app="*")))
    for path in files:
        apps[path.parent.name] = compose_images(path)
    if (len(files) != COMPOSE_FILE_COUNT or len(set().union(*apps.values())) != IMAGE_VARIABLE_COUNT
            or not all(apps.values())):
        raise ValueError("review changes to the image inventory")
    return apps


def app_variables(app: str, project: str, gateway: str, port: int) -> dict[str, str]:
    """The per-application compose variables for a deployment on ``gateway`` with the port block at ``port``."""
    origin = f"http://{gateway}:{port}"
    values: dict[str, Any] = dict(
        PROJECT=project, PORT=port, HTTP_PORT=port, DB_PORT=port + DB_PORT_OFFSET,
        CONTROL_PORT=port + CONTROL_PORT_OFFSET, CONTROL_URL=f"http://{LOOPBACK}:{port + CONTROL_PORT_OFFSET}",
        URL=origin, HOST=gateway, DOMAIN=f"{gateway}:{port}", SITE_URL=origin,
        ROOT_URL=origin + ("/" if app in ROOT_URL_SLASH else ""))
    values.update({name: port + offset for name, offset in EXTRA_PORTS.get(app, {}).items()})
    prefix = f"{COMPOSE_PREFIX}{app.upper()}_"
    return {prefix + name: str(value) for name, value in values.items()}


def compose_environment(app: str, project: str, gateway: str, port: int, token: str,
                        base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for the compose commands of one application: ``base`` (default: this process's
    environment) without any variable of another deployment, plus this deployment's variables."""
    base = os.environ if base is None else base
    env = {key: value for key, value in base.items() if not key.startswith((COMPOSE_PREFIX, "COMPOSE_"))}
    env.update({CONTROL_TOKEN_VARIABLE: token, "COMPOSE_DISABLE_ENV_FILE": "1"})
    env.update(app_variables(app, project, gateway, port))
    return env


def network_override(config: Mapping[str, Any], gateway: str, port: int,
                     subnet: ipaddress.IPv4Network | None) -> str:
    """A compose override that republishes every port of ``config`` on the loopback address and on
    ``gateway`` only, and gives each network a range out of ``subnet``. Raises ``RuntimeError`` for a host bind
    mount or a port outside the application's block."""
    lines = ["services:"]
    for name, service in config["services"].items():
        if any(volume["type"] == "bind" for volume in service.get("volumes", [])):
            raise RuntimeError(f"{name}: host bind mount in application image")
        if not service.get("ports"):
            continue
        lines.extend([f"  {name}:", "    ports: !override"])
        for mapping in service["ports"]:
            published = int(mapping["published"])
            if not port <= published < port + PORT_BLOCK:
                raise RuntimeError(f"unexpected port {published} in {name}")
            for address in (LOOPBACK, gateway):
                lines.append(f'      - "{address}:{published}:{mapping["target"]}"')
    if subnet:
        lines.append("networks:")
        blocks = subnet.subnets(new_prefix=SERVICE_NETWORK_PREFIX)
        for name in config["networks"]:
            lines.extend([f"  {name}:", "    ipam:", "      config:", f"        - subnet: {next(blocks)}"])
    return "\n".join(lines) + "\n"


def check_isolated_network(network: Mapping[str, Any], containers: Sequence[Mapping[str, Any]]) -> None:
    """Raise ``RuntimeError`` unless only the relay service joins another network or publishes ports."""
    mode = network.get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4")
    if network["Driver"] != "bridge" or not network["Internal"] or network["EnableIPv6"] or mode != "isolated":
        raise RuntimeError("Nextcloud requires an isolated internal IPv4 bridge")
    private = set()
    for container in containers:
        service = container["Config"]["Labels"]["com.docker.compose.service"]
        if service == ISOLATED_RELAY:
            continue
        private.add(service)
        host = container["HostConfig"]
        interfaces = container["NetworkSettings"]["Networks"]
        if (set(interfaces) != {network["Name"]} or interfaces[network["Name"]].get("Gateway")
                or host.get("PortBindings") or host.get("Dns") != [LOOPBACK]):
            raise RuntimeError(f"unexpected Nextcloud network access for {service}")
    if private != ISOLATED_BACKENDS:
        raise RuntimeError("unexpected Nextcloud backend services")


Run = Callable[..., str]
"""``run(args, env=None, capture=False) -> str``: run a command and return its standard output (empty unless
``capture``). Raises ``subprocess.CalledProcessError`` on a non-zero exit status."""


def run_command(args: Sequence[str], env: Mapping[str, str] | None = None, capture: bool = False) -> str:
    """The default :data:`Run`: a subprocess without standard input; its output goes to standard error unless
    it is captured."""
    done = subprocess.run(list(args), env=None if env is None else dict(env), timeout=COMMAND_TIMEOUT_S, check=True,
                          stdin=subprocess.DEVNULL, text=True, stdout=subprocess.PIPE if capture else sys.stderr)
    return done.stdout or ""


def bridge_gateway(run: Run = run_command) -> str:
    """The IPv4 gateway of Docker's default bridge: the address containers reach the host at."""
    bridge, = json.loads(run(["docker", "network", "inspect", "bridge"], capture=True))
    for config in bridge["IPAM"]["Config"]:
        if config.get("Gateway") and ipaddress.ip_address(config["Gateway"]).version == 4:
            return str(ipaddress.IPv4Address(config["Gateway"]))
    raise ValueError("the default Docker bridge needs an IPv4 gateway")


def container_user_args(run: Run = run_command) -> str:
    """``docker run`` arguments that make a container write files as the caller: the caller's numeric ids,
    unless the daemon is rootless or remaps users (host ids would then be mapped twice)."""
    raw = run(["docker", "info", "--format", "{{json .SecurityOptions}}"], capture=True)
    options = {option.split(",", 1)[0] for option in json.loads(raw) or []}
    args = "--pull=never"
    if os.geteuid() and not options.intersection({"name=rootless", "name=userns"}):
        args += f" --user={os.geteuid()}:{os.getegid()} --env=HOME=/tmp"
    return args


def wait_control(url: str, token: str, timeout_s: float = CONTROL_READY_TIMEOUT_S) -> dict[str, Any]:
    """Return the status of the environment service at ``url`` once it reports ready; raise ``TimeoutError``
    after ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    request = urllib.request.Request(url + "/status", headers={SERVICE_TOKEN_HEADER: token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(request, timeout=CONTROL_REQUEST_TIMEOUT_S) as response:
                status = json.load(response)
                if isinstance(status, dict) and status.get("ready"):
                    return status
        except (OSError, ValueError):
            pass
        time.sleep(CONTROL_POLL_S)
    raise TimeoutError(f"environment service not ready at {url}")


def check_service(app: str, status: Mapping[str, Any] | None, env_api: str | None,
                  service_digest: str | None) -> None:
    """Raise :class:`EnvApiMismatch` unless the started environment service reports the interface version
    and the source digest the environment package records (``None``: not compared)."""
    if status is None:
        return
    reported = status.get("env_api")
    if reported not in SUPPORTED_ENV_API or (env_api is not None and reported != env_api):
        raise EnvApiMismatch(f"{app}: the started image reports interface version {reported!r}; expected "
                             f"{env_api or ' or '.join(SUPPORTED_ENV_API)!r}. Use the environment package that "
                             f"matches this version of duplexcua")
    if service_digest is not None and status.get("service_digest") != service_digest:
        raise EnvApiMismatch(f"{app}: the started image was built from another version of the environment "
                             f"service ({status.get('service_digest')!r}) than the package records "
                             f"({service_digest!r})")


def _compose(project: str, compose_file: str | Path, override: str | Path | None = None) -> list[str]:
    command = ["docker", "compose", "--project-name", project, "-f", str(compose_file)]
    return command + (["-f", str(override)] if override else [])


def project_up(compose_file: Path, app: str, project: str, env: Mapping[str, str], scratch: Path, gateway: str,
               port: int, subnet: ipaddress.IPv4Network | None, *, run: Run = run_command,
               wait: Callable[[str, str], Any] = wait_control) -> tuple[Path, dict[str, str], Any]:
    """Start one application and wait for its environment service. Returns the network override file written
    to ``scratch`` (needed again to take the project down), ``{image name: image id}`` of its containers and
    the service's status. Nothing is cleaned up when a step fails: the caller takes the project down."""
    if app == ISOLATED_APP:
        version = run(["docker", "version", "--format", "{{.Server.Version}}"], env, capture=True)
        if int(version.split(".", 1)[0]) < ISOLATED_MIN_ENGINE:
            raise RuntimeError(f"Nextcloud isolation requires Docker Engine {ISOLATED_MIN_ENGINE} or newer")
    config = json.loads(run(_compose(project, compose_file) + ["config", "--format", "json"], env, capture=True))
    override = scratch / f"{app}-network.yml"
    override.write_text(network_override(config, gateway, port, subnet))
    compose = _compose(project, compose_file, override)
    print(f"Starting {project} on port {port}", file=sys.stderr, flush=True)
    run(compose + ["up", "-d", "--pull", "never", "--no-build"], env)
    ids = run(compose + ["ps", "--all", "--quiet"], env, capture=True).split()
    if len(ids) != len(config["services"]):
        raise RuntimeError("missing containers")
    containers = json.loads(run(["docker", "inspect", *ids], env, capture=True))
    if [m["Destination"] for c in containers for m in c["Mounts"] if m["Type"] == "bind"]:
        raise RuntimeError("unexpected bind mounts")
    if app == ISOLATED_APP:
        name = config["networks"]["default"]["name"]
        network, = json.loads(run(["docker", "network", "inspect", name], env, capture=True))
        check_isolated_network(network, containers)
    status = wait(f"http://{LOOPBACK}:{port + CONTROL_PORT_OFFSET}", env[CONTROL_TOKEN_VARIABLE])
    return override, {c["Config"]["Image"]: c["Image"] for c in containers}, status


def project_down(compose_file: str | Path, project: str, env: Mapping[str, str],
                 override: str | Path | None = None, *, run: Run = run_command) -> None:
    """Take one application down, with its volumes. A missing override file is left out."""
    if override is not None and not Path(override).is_file():
        override = None
    run(_compose(project, compose_file, override) + ["down", "--volumes", "--timeout", str(DOWN_TIMEOUT_S)], env)


@dataclass(frozen=True)
class Project:
    """One application's compose project in a deployment."""

    project: str
    port: int
    compose_file: str
    override: str | None = None


@dataclass(frozen=True)
class Deployed:
    """A running deployment: where each application is reached, and the token of its environment services.
    ``projects`` and ``images`` are what :func:`take_down` needs; ``images`` maps every image variable of the
    deployment, the browser image's included, to the local image id."""

    endpoints: Mapping[str, AppEndpoint]
    token: str
    gateway: str
    projects: Mapping[str, Project] = field(default_factory=dict)
    images: Mapping[str, str] = field(default_factory=dict)

    def environment(self) -> dict[str, str]:
        """The ``DUPLEXCUA_WEB_*`` variables that describe this deployment to a trial process: the application
        host, the control token, and every application's URL, control URL, project and parameters."""
        return {APP_HOST_ENV: self.gateway, **endpoint_environment(self.endpoints, self.token)}

    def to_json(self) -> dict[str, Any]:
        """A JSON record of the deployment. It contains the control token: store it readable by the owner
        only."""
        return {"gateway": self.gateway, "token": self.token, "images": dict(self.images),
                "apps": {app: {"url": e.url, "control_url": e.control_url, "project": e.project,
                               "params": dict(e.params),
                               **({"port": self.projects[app].port, "compose_file": self.projects[app].compose_file,
                                   "override": self.projects[app].override} if app in self.projects else {})}
                         for app, e in self.endpoints.items()}}

    @classmethod
    def from_json(cls, record: Mapping[str, Any]) -> "Deployed":
        endpoints, projects = {}, {}
        for app, row in record["apps"].items():
            endpoints[app] = AppEndpoint(app, row["url"], row["control_url"], row.get("project"),
                                         dict(row.get("params") or {}))
            if row.get("compose_file"):
                projects[app] = Project(row["project"], int(row["port"]), row["compose_file"], row.get("override"))
        return cls(endpoints, record["token"], record["gateway"], projects, dict(record.get("images") or {}))


def take_down(deployed: Deployed, *, run: Run = run_command) -> list[str]:
    """Take every project of ``deployed`` down, with its volumes. Returns the applications whose project could
    not be taken down (the others are still tried)."""
    failed = []
    for app, project in deployed.projects.items():
        env = compose_environment(app, project.project, deployed.gateway, project.port, deployed.token)
        env.update(deployed.images)
        try:
            project_down(project.compose_file, project.project, env, project.override, run=run)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            failed.append(app)
    return failed


class ComposeDeployment:
    """The applications of one deployment.

    ``compose_dir`` holds ``<app>/docker-compose.yml``. ``images`` maps every image variable of the
    selected applications to the local image to run. ``env_api`` and ``service_digest``: what the
    environment package records; a started service that reports something else fails the deployment.
    Applications get the port blocks ``base_port``, ``base_port + 10``, ... in the order given; ``subnet`` is
    split into one ``/27`` per application.
    ``params`` adds reset-plan parameters per application to the endpoints. ``scratch`` is where the network
    override files are written: a directory that outlives the deployment when it is taken down by another
    process; without it a temporary directory is used and removed by :meth:`down`.

    As a context manager the applications are up between ``__enter__`` and ``__exit__``.
    """

    def __init__(self, compose_dir: str | Path, apps: Sequence[str], images: Mapping[str, str], *,
                 base_port: int = BASE_PORT, subnet: ipaddress.IPv4Network | None = None,
                 params: Mapping[str, Mapping[str, str]] | None = None, run: Run = run_command,
                 scratch: str | Path | None = None, wait: Callable[[str, str], Any] = wait_control,
                 env_api: str | None = None, service_digest: str | None = None) -> None:
        if not 1024 <= base_port <= 65536 - PORT_BLOCK * len(apps):
            raise ValueError("invalid port range")
        if subnet and subnet.prefixlen > APP_NETWORK_PREFIX - (len(apps) - 1).bit_length():
            raise ValueError(f"reserve at least one /{APP_NETWORK_PREFIX} per selected app")
        self.compose_dir = Path(compose_dir)
        self.apps = tuple(apps)
        self.images = dict(images)
        self.base_port = base_port
        self.subnet = subnet
        self.params = params or {}
        self.run, self.wait = run, wait
        self.env_api, self.service_digest = env_api, service_digest
        self.scratch = Path(scratch) if scratch is not None else None
        self._temporary: tempfile.TemporaryDirectory | None = None
        self._deployed: Deployed | None = None

    def port(self, app: str) -> int:
        """The first host port of ``app``'s block."""
        return self.base_port + self.apps.index(app) * PORT_BLOCK

    def endpoint(self, app: str, project: str, gateway: str) -> AppEndpoint:
        """Where ``app`` is reached on ``gateway``, by containers and by this host alike. Its parameters are
        the application's compose variables under their lower-case names (``port``, ``db_port``, ``domain``,
        ...) and the ones given to the constructor."""
        port = self.port(app)
        prefix = f"{COMPOSE_PREFIX}{app.upper()}_"
        params = {name[len(prefix):].lower(): value
                  for name, value in app_variables(app, project, gateway, port).items()}
        for name in ENDPOINT_FIELDS:
            del params[name.lower()]
        params.update(self.params.get(app, {}))
        return AppEndpoint(app, f"http://{gateway}:{port}", f"http://{gateway}:{port + CONTROL_PORT_OFFSET}",
                           project, params)

    def up(self) -> Deployed:
        """Start every application, in the order given. When one fails to start, the ones started so far
        (and the failed one) are taken down again and the error is raised."""
        run = self.run
        gateway = bridge_gateway(run)
        if self.scratch is None:
            self._temporary = tempfile.TemporaryDirectory(prefix="duplexcua-")
            scratch = Path(self._temporary.name)
        else:
            scratch = self.scratch
            scratch.mkdir(parents=True, exist_ok=True)
        networks = self.subnet.subnets(new_prefix=APP_NETWORK_PREFIX) if self.subnet else None
        token = secrets.token_hex(32)
        variables = inventory(self.compose_dir)
        endpoints: dict[str, AppEndpoint] = {}
        projects: dict[str, Project] = {}
        try:
            for app in self.apps:
                project = f"{PROJECT_PREFIX}{app}-{secrets.token_hex(8)}"
                port, compose_file = self.port(app), compose_path(self.compose_dir, app)
                env = compose_environment(app, project, gateway, port, token)
                for key in [k for k in env if k.startswith(IMAGE_PREFIX)]:
                    del env[key]
                env.update(self.images)
                env["no_proxy"] = env["NO_PROXY"] = f"{LOOPBACK},localhost,{gateway}"
                projects[app] = Project(project, port, str(compose_file), str(scratch / f"{app}-network.yml"))
                _, started, status = project_up(compose_file, app, project, env, scratch, gateway, port,
                                                next(networks) if networks else None, run=run, wait=self.wait)
                if set(started.values()) != {self.images[name] for name in variables[app]}:
                    raise RuntimeError(f"{app} started unexpected images")
                check_service(app, status if isinstance(status, Mapping) else None, self.env_api,
                              self.service_digest)
                endpoints[app] = self.endpoint(app, project, gateway)
        except BaseException:
            take_down(Deployed({}, token, gateway, projects, self.images), run=run)
            self._cleanup()
            raise
        self._deployed = Deployed(endpoints, token, gateway, projects, dict(self.images))
        return self._deployed

    def down(self) -> list[str]:
        """Take down what :meth:`up` started; returns the applications that could not be taken down."""
        deployed, self._deployed = self._deployed, None
        try:
            return take_down(deployed, run=self.run) if deployed is not None else []
        finally:
            self._cleanup()

    def _cleanup(self) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def __enter__(self) -> Deployed:
        return self.up()

    def __exit__(self, *exc: object) -> None:
        self.down()
