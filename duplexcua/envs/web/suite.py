"""The Web suite as the batch driver sees it: a deployment of the applications and one environment per item.

``$DUPLEXCUA_ENV_DIR/web/`` holds everything about the environment on this host::

    package.json       where the environment package is (written by ``duplexcua env pull``)
    deployment.json    the running deployment: endpoints, compose projects, service token (owner-readable only)
    deployment/        the network override files of the running compose projects
    provision/         receipts of the applications installed on this host (:mod:`duplexcua.envs.web.provision`)
    work/              lock files of the applications, shared by every run on this deployment

:func:`deploy` starts the applications and writes ``deployment.json``; :func:`teardown` reads it, takes them
down and removes it. A run uses the recorded deployment (:func:`load_deployment`) through a
:class:`WebRuntime`.

The application modules read where their application is from ``DUPLEXCUA_WEB_*`` environment variables when
they are imported. :func:`activate` sets those variables for this process from a deployment; it must run
before any of them is imported, and a process can serve one deployment only.
"""
from __future__ import annotations

import datetime
import ipaddress
import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from duplexcua.envs.web.deployment import (BASE_PORT, ComposeDeployment, Deployed, Run, compose_images,
                                           run_command, take_down)
from duplexcua.envs.web.package import (SUITE, EnvPackage, PackageError, ensure_images, env_dir, open_package,
                                        verify_package)
from duplexcua.envs.web.provider import WORK_DIR_ENV, ControlServiceProvider, ProviderError

POINTER_FILE, STATE_FILE, SCRATCH_DIR, WORK_DIR = "package.json", "deployment.json", "deployment", "work"
PROVISION_DIR = "provision"
STATE_VERSION = 1
URL_MODULES = ("duplexcua.envs.web.urls",)


class DeploymentError(RuntimeError):
    """The environment is not deployed, or its record does not fit the request."""


def suite_dir(root: str | os.PathLike[str] | None = None) -> Path:
    return env_dir(root) / SUITE


# ------------------------------------------------------------------------------------------- the package
def register_package(root: str | os.PathLike[str], compose_dir: str | os.PathLike[str] | None = None,
                     source: Mapping[str, Any] | None = None, env_root: str | os.PathLike[str] | None = None) -> Path:
    """Record where the environment package is, so later commands find it."""
    directory = suite_dir(env_root)
    directory.mkdir(parents=True, exist_ok=True)
    record = {"version": 1, "root": str(Path(root).expanduser().resolve()),
              "compose_dir": str(Path(compose_dir).expanduser().resolve()) if compose_dir else None,
              "source": dict(source or {})}
    path = directory / POINTER_FILE
    path.write_text(json.dumps(record, indent=1) + "\n")
    return path


def package_source(env_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Where the recorded package came from, and whether its images were verified; empty when nothing is recorded."""
    try:
        return dict(json.loads((suite_dir(env_root) / POINTER_FILE).read_bytes()).get("source") or {})
    except (OSError, ValueError):
        return {}


def registered_package(env_root: str | os.PathLike[str] | None = None) -> EnvPackage:
    """The package ``duplexcua env pull`` recorded. Raises :class:`PackageError` when there is none."""
    path = suite_dir(env_root) / POINTER_FILE
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        raise PackageError("no Web environment package on this host yet. Get it with: duplexcua env pull web") from None
    package = open_package(record["root"], record.get("compose_dir"))
    return replace(package, hub_commit=(record.get("source") or {}).get("commit"))


# ------------------------------------------------------------------------------------------- deployment state
@dataclass(frozen=True)
class Deployment:
    """A recorded deployment: the running applications and the package they came from."""

    deployed: Deployed
    package: Mapping[str, Any]  # identity of the environment package
    work_dir: Path
    started_utc: str | None = None
    local_images: Mapping[str, str] | None = None  # images the user chose instead of the package's
    browser_variable: str | None = None  # the image variable of the browser image

    @property
    def apps(self) -> tuple[str, ...]:
        return tuple(self.deployed.endpoints)

    @property
    def browser_image(self) -> str | None:
        """The local id of the package's browser image, None when the package has none."""
        variable = self.browser_variable
        return self.deployed.images.get(variable) if variable else None

    def app_images(self, app: str) -> dict[str, str]:
        """``{image variable: local image id}`` of the containers of one application."""
        project = self.deployed.projects.get(app)
        if project is None:
            return {}
        names = compose_images(Path(project.compose_file))
        return {name: self.deployed.images[name] for name in sorted(names)}

    def identity(self) -> dict[str, Any]:
        """What a plan, and every trial's ``meta.json``, records about the environment: the package (lock
        digest, archive digest, interface version, service digest, image digests) and the local images the user
        chose instead. It does not depend on which applications are deployed, so a run can be resumed on another
        deployment of the same package; the images a trial ran on are in its own ``environment`` record."""
        out = {"package": dict(self.package)}
        if self.local_images:
            out["local_images"] = dict(self.local_images)
        return out


def _write_private(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        handle.write(text)
    os.replace(temporary, path)


def save_deployment(deployment: Deployment, env_root: str | os.PathLike[str] | None = None) -> Path:
    path = suite_dir(env_root) / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"version": STATE_VERSION, "suite": SUITE, "started_utc": deployment.started_utc,
              "package": dict(deployment.package), "work_dir": str(deployment.work_dir),
              "local_images": dict(deployment.local_images or {}),
              "browser": deployment.browser_variable, **deployment.deployed.to_json()}
    _write_private(path, json.dumps(record, indent=1) + "\n")
    return path


def load_deployment(env_root: str | os.PathLike[str] | None = None) -> Deployment | None:
    """The recorded deployment, or None when nothing is deployed."""
    path = suite_dir(env_root) / STATE_FILE
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_bytes())
        if record.get("version") != STATE_VERSION:
            raise ValueError("unsupported version")
        return Deployment(Deployed.from_json(record), record["package"], Path(record["work_dir"]),
                          record.get("started_utc"), record.get("local_images") or None, record.get("browser"))
    except (ValueError, KeyError, TypeError) as exc:
        raise DeploymentError(f"{path} is damaged ({exc}); take the applications down with "
                              f"`duplexcua env down web --force` and deploy again") from None


def deploy(package: EnvPackage, apps: Sequence[str], *, env_root: str | os.PathLike[str] | None = None,
           base_port: int = BASE_PORT, subnet: ipaddress.IPv4Network | None = None,
           local_images: Mapping[str, str] | None = None, run: Run = run_command, verify: bool = True,
           wait: Any = None) -> Deployment:
    """Verify the package, load its images, start ``apps`` and record the deployment. Raises
    :class:`DeploymentError` when a deployment is already recorded."""
    if load_deployment(env_root) is not None:
        raise DeploymentError("a deployment is already recorded on this host. See it with `duplexcua env status "
                              "web`; take it down with `duplexcua env down web` before deploying again")
    verify_package(package, apps, archive=verify)
    directory = suite_dir(env_root)
    local = dict(local_images or {})
    for app in package.provision:
        if app in apps and not set(package.provision_spec(app)["images"]) <= set(local):
            from duplexcua.envs.web.provision import provision

            local = {**provision(package, app, directory / PROVISION_DIR, run=run), **local}
    images = ensure_images(package, apps, run, local)
    options = {"wait": wait} if wait is not None else {}
    compose = ComposeDeployment(package.compose_dir, apps, images, base_port=base_port, subnet=subnet,
                                params=package.params, run=run, scratch=directory / SCRATCH_DIR,
                                env_api=package.env_api, service_digest=package.service_sha256, **options)
    deployed = compose.up()
    deployment = Deployment(deployed, package.identity(), directory / WORK_DIR,
                            datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                            dict(local_images or {}) or None, package.browser_variable)
    deployment.work_dir.mkdir(parents=True, exist_ok=True)
    try:
        save_deployment(deployment, env_root)
    except BaseException:
        take_down(deployed, run=run)
        raise
    return deployment


def teardown(env_root: str | os.PathLike[str] | None = None, run: Run = run_command, force: bool = False) -> list[str]:
    """Take the recorded deployment down and forget it. Returns the applications taken down. When a project
    cannot be taken down the record is kept, unless ``force``."""
    path = suite_dir(env_root) / STATE_FILE
    try:
        deployment = load_deployment(env_root)
    except DeploymentError:
        if not force:
            raise
        path.unlink(missing_ok=True)
        return []
    if deployment is None:
        return []
    if deployment.browser_variable:
        from duplexcua.envs.web.browser_container import remove_left_over

        remove_left_over(deployment.work_dir, run)
    failed = take_down(deployment.deployed, run=run)
    if failed and not force:
        raise DeploymentError(f"could not take down: {', '.join(failed)}. Check `docker compose ls`; when the "
                              f"projects are gone, clear the record with `duplexcua env down web --force`")
    path.unlink(missing_ok=True)
    return [app for app in deployment.apps if app not in failed]


# ------------------------------------------------------------------------------------------- one process, one deployment
def activate(deployment: Deployment, environ: Any = None) -> dict[str, str]:
    """Describe ``deployment`` to the application modules of this process: set the ``DUPLEXCUA_WEB_*``
    variables they read at import. Raises :class:`DeploymentError` when they were imported before with other
    values. Returns the variables set."""
    environ = os.environ if environ is None else environ
    values = {**deployment.deployed.environment(), WORK_DIR_ENV: str(deployment.work_dir)}
    loaded = [name for name in sys.modules if name in URL_MODULES or name.startswith(
        ("duplexcua.envs.web.apps.", "duplexcua.envs.web.clients.", "duplexcua.envs.web.checks."))]
    if loaded and any(environ.get(key) != value for key, value in values.items()):
        raise DeploymentError("the Web application modules were loaded before the deployment was known; "
                              "start a new process for this deployment")
    environ.update(values)
    return values


def seed_parameters(apps: Sequence[str]) -> dict[str, dict[str, str]]:
    """Reset-plan parameters that are facts of the seeded accounts, read from the application clients (the
    one place that names them). Call after :func:`activate`: importing a client fixes its URLs."""
    from importlib import import_module

    def client(name: str) -> Any:
        return import_module(f"duplexcua.envs.web.clients.{name}")

    sources = {
        "mastodon": lambda: {"ready_token": client("mastodon").JORDAN_READ_TOKEN},
        "moodle": lambda: {"ready_token": client("moodle").CHECKER_TOKEN},
        "nextcloud": lambda: {"user": client("nextcloud").USER, "user_password": client("nextcloud").USER_PASSWORD},
        "news": lambda: {"site_name": import_module("duplexcua.envs.web.apps.news").DISPLAY_NAME},
        "finance": lambda: {"token_user": client("finance").USER_EMAIL},
    }
    return {app: sources[app]() for app in apps if app in sources}


class WebRuntime:
    """The Web suite for the batch driver (:class:`duplexcua.runner.batch.SuiteRuntime`), on one deployment.

    Every trial gets a fresh browser, tool server and environment; the provider locks the item's application,
    restores its seeded state before the trial and releases it when the trial's final state was collected.
    The runtime and its provider live for the whole run and hold configuration only; what the application
    modules keep while a trial runs belongs to the environment (:mod:`duplexcua.envs.web.trial_state`).

    The browser and the browser tools of a trial run in a container of the package's browser image. With
    ``DUPLEXCUA_WEB_CHROME`` set to a Chromium executable (or with a package that has no browser image) they
    run on this host instead, which then needs that Chromium and ``playwright-mcp``.
    """

    fatal = (ProviderError,)

    def __init__(self, deployment: Deployment, *, browser_exec: Any = None) -> None:
        from duplexcua.envs.web.browser_container import host_browser_requested
        from duplexcua.envs.web.profile import WEB_PROFILE

        self.profile = WEB_PROFILE
        self.deployment = deployment
        self.browser_image = None if host_browser_requested() else deployment.browser_image
        self._browser_exec = browser_exec
        activate(deployment)
        endpoints = dict(deployment.deployed.endpoints)
        for app, params in seed_parameters(list(endpoints)).items():
            endpoint = endpoints[app]
            endpoints[app] = replace(endpoint, params={**params, **endpoint.params})
        self.provider = ControlServiceProvider(
            endpoints, deployment.work_dir, token=deployment.deployed.token,
            expected_env_api=deployment.package.get("env_api"),
            expected_service_digest=deployment.package.get("service_sha256"))

    def identity(self) -> dict[str, Any]:
        return self.deployment.identity()

    def apps(self, card: Mapping[str, Any]) -> tuple[str, ...]:
        return (card["app"],)

    def check(self, cards: Sequence[Mapping[str, Any]]) -> None:
        """Raise :class:`DeploymentError` unless every application the cards need is deployed."""
        missing = sorted({app for card in cards for app in self.apps(card)} - set(self.deployment.apps))
        if missing:
            raise DeploymentError(
                f"the selected items need application(s) that are not deployed: {', '.join(missing)}. Deploy "
                f"them with: duplexcua env down web && duplexcua env up web --apps "
                f"{','.join(sorted(set(self.deployment.apps) | set(missing)))}")

    def environment(self, card: Mapping[str, Any], policy: Any) -> Any:
        """A new environment for one attempt. ``policy``: the trial rules the attempt's session declares
        (:class:`duplexcua.api.TrialPolicy`); its ``screenshots`` rule is the environment's."""
        from duplexcua.envs.web import dom_state
        from duplexcua.envs.web.apps import get_app
        from duplexcua.envs.web.checks import run_check
        from duplexcua.envs.web.env import WebEnvironment, WebParts
        from duplexcua.envs.web.profile import WEB_SETTINGS

        if self.browser_image:
            from duplexcua.envs.web.browser_container import (BrowserContainer, ContainerBrowser,
                                                              ContainerBrowserTools, ContainerWebEnvironment)

            options = {"exec": self._browser_exec} if self._browser_exec is not None else {}
            browser: Any = ContainerBrowser(
                BrowserContainer(self.browser_image, owner=self.deployment.work_dir, **options))
            tools: Any = ContainerBrowserTools()
            environment_class: Any = ContainerWebEnvironment
            where = {"runs": "container", "image": self.browser_image}
        else:
            from duplexcua.envs.web.browser import Browser, chrome_path
            from duplexcua.envs.web.tools import BrowserTools

            browser, tools, environment_class = Browser(), BrowserTools(), WebEnvironment
            where = {"runs": "host", "executable": chrome_path()}
        parts = WebParts(get_app(card["app"]), browser, tools, dom_state, run_check, self.provider)
        return environment_class(card, parts, replace(WEB_SETTINGS, screenshots=policy.screenshots),
                                 identity={"images": self.deployment.app_images(card["app"]), "browser": where})

    async def restore(self, apps: Sequence[str]) -> None:
        await self.provider.restore(list(apps))
