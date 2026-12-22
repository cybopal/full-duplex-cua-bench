"""Where the Web applications run and how a trial gets them in their seeded state.

A provider hands out a lease on the applications of one trial: it locks them, restores their seeded state and
returns when they are ready. The lease is held until the trial's final state was collected, so two trials
never touch the same application at once: lock, reset, trial, final state, unlock.

:class:`ControlServiceProvider` works with applications that are already deployed from the images of the
environment package. Each image runs the environment service (env-api v1), which restores the data from the
seed inside the image and performs every step that needs the inside of a container. A reset is therefore one
authenticated request per application (``POST /reset``), followed by readiness polling: of the service
(``GET /status``) and of the application itself, from this host. The trial process needs no access to the
containers.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import urlsplit

import aiohttp

from duplexcua.envs.web.image_names import SERVICE_TOKEN_HEADER
from duplexcua.envs.web.reset_plans import RESET_PLANS, AppEndpoint, Http, ImapGreeting, Probe, Ready, ResetPlan

ENV_PREFIX = "DUPLEXCUA_WEB_"
WORK_DIR_ENV = ENV_PREFIX + "WORK_DIR"  # directory shared by every process that uses the same applications
APP_HOST_ENV = ENV_PREFIX + "APP_HOST"  # the host the applications are published on
CONTROL_TOKEN_ENV = ENV_PREFIX + "CONTROL_TOKEN"
CONTROL_TIMEOUT_ENV = ENV_PREFIX + "CONTROL_TIMEOUT"  # seconds
ENDPOINT_FIELDS = ("URL", "CONTROL_URL", "PROJECT")  # DUPLEXCUA_WEB_<APP>_<FIELD>; anything else is a parameter

CONTROL_TIMEOUT_S = 180.0
RESET_TRIES = 3
RESET_RETRY_S = 2.0
PROBE_TIMEOUT_S = 5.0  # one readiness request
LOCK_DIR = "scratch/locks"  # below the work directory
LOCK_SUFFIX = ".lock"
SERVICE_READY_TIMEOUT_S = 120.0  # how long the service may report "not ready" after a reset
SERVICE_POLL_S = 0.2
PUBLIC_URL = "public_url"  # reset parameter: the origin the browser reaches the application at
# Versions of the environment-service interface this code works with. An image that reports another version,
# or none (images older than the versioned interface), is refused.
SUPPORTED_ENV_API = ("1",)


class ProviderError(RuntimeError):
    """The applications could not be locked, reset or reached."""


class EnvApiMismatch(ProviderError):
    """The environment service of an image has an interface version this code cannot work with."""


class AppLease(Protocol):
    """The applications of one trial, locked and in their seeded state until :meth:`release`."""

    env_api: str | None  # interface version reported by the control service, if any
    service_digest: str | None

    async def release(self) -> None: ...


class WebProvider(Protocol):
    async def lease(self, apps: Sequence[str]) -> AppLease:
        """Lock the applications (in name order), restore their seeded state, return when they are ready."""


class AppLocks:
    """Exclusive locks on applications, shared by every process that uses the same lock directory.

    Locks are taken in name order, so two holders that need overlapping sets never wait for each other in a
    cycle. A lock is an ``flock`` on ``<directory>/<app>.lock`` and ends with :meth:`release` or with the
    process.
    """

    def __init__(self, directory: str | Path, apps: Sequence[str]) -> None:
        self.directory = Path(directory)
        self.apps = tuple(sorted(set(apps)))
        self._files: list[Any] = []

    def paths(self) -> tuple[Path, ...]:
        """The lock files, in the order they are taken."""
        return tuple(self.directory / (app + LOCK_SUFFIX) for app in self.apps)

    def _acquire(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for path in self.paths():
            handle = open(path, "w")
            self._files.append(handle)
            fcntl.flock(handle, fcntl.LOCK_EX)

    async def acquire(self) -> None:
        """Take every lock, waiting as long as it takes."""
        try:
            await asyncio.to_thread(self._acquire)
        except BaseException:
            self.release()
            raise

    def release(self) -> None:
        while self._files:
            self._files.pop().close()


@dataclass
class ControlLease:
    """A lease of :class:`ControlServiceProvider`. ``status`` holds each application's environment-service
    status after the reset."""

    locks: AppLocks
    status: Mapping[str, Mapping[str, Any]]
    env_api: str | None = None
    service_digest: str | None = None

    async def release(self) -> None:
        self.locks.release()


def endpoints_from_env(apps: Sequence[str], env: Mapping[str, str] | None = None) -> dict[str, AppEndpoint]:
    """The endpoints of ``apps`` from ``DUPLEXCUA_WEB_<APP>_URL``, ``..._CONTROL_URL``, ``..._PROJECT``
    (optional) and, as reset-plan parameters, every other ``DUPLEXCUA_WEB_<APP>_<NAME>`` (``<name>`` in lower
    case)."""
    env = os.environ if env is None else env
    endpoints = {}
    for app in apps:
        prefix = f"{ENV_PREFIX}{app.upper()}_"
        values = {key[len(prefix):]: value for key, value in env.items() if key.startswith(prefix)}
        missing = [prefix + name for name in ("URL", "CONTROL_URL") if not values.get(name)]
        if missing:
            raise ProviderError(f"{app}: set {' and '.join(missing)}")
        params = {name.lower(): value for name, value in values.items() if name not in ENDPOINT_FIELDS}
        endpoints[app] = AppEndpoint(app, values["URL"].rstrip("/"), values["CONTROL_URL"].rstrip("/"),
                                     values.get("PROJECT") or None, params)
    return endpoints


def endpoint_environment(endpoints: Mapping[str, AppEndpoint], token: str | None = None) -> dict[str, str]:
    """The variables from which :func:`endpoints_from_env` and :meth:`ControlServiceProvider.from_env` rebuild
    ``endpoints`` in another process."""
    env = {CONTROL_TOKEN_ENV: token} if token else {}
    for app, endpoint in endpoints.items():
        prefix = f"{ENV_PREFIX}{app.upper()}_"
        env.update({prefix + "URL": endpoint.url, prefix + "CONTROL_URL": endpoint.control_url})
        if endpoint.project:
            env[prefix + "PROJECT"] = endpoint.project
        env.update({prefix + name.upper(): value for name, value in endpoint.params.items()})
    return env


class ControlServiceProvider:
    """Applications that are already deployed and reachable, reset through their environment services.

    ``work_dir`` holds the lock files, and the values a reset returns for the final-state checks; it must be
    the same for every process that uses these applications. ``token`` is sent to the services.
    ``expected_env_api`` and ``expected_service_digest``: what the environment package declares; every service
    must then report exactly these. Without them the reported interface version must be one of
    ``SUPPORTED_ENV_API``.
    """

    def __init__(self, endpoints: Mapping[str, AppEndpoint], work_dir: str | Path, *, token: str | None = None,
                 control_timeout_s: float = CONTROL_TIMEOUT_S, plans: Mapping[str, ResetPlan] = RESET_PLANS,
                 expected_env_api: str | None = None, expected_service_digest: str | None = None) -> None:
        self.endpoints = dict(endpoints)
        self.work_dir = Path(work_dir)
        self.lock_dir = self.work_dir / LOCK_DIR
        self.token = token or None
        self.control_timeout_s = control_timeout_s
        self.plans = plans
        self.expected_env_api = expected_env_api
        self.expected_service_digest = expected_service_digest

    @classmethod
    def from_env(cls, apps: Sequence[str], env: Mapping[str, str] | None = None,
                 **options: Any) -> "ControlServiceProvider":
        """A provider for ``apps`` configured by ``DUPLEXCUA_WEB_*`` variables: the work directory, the
        control token and timeout, and the endpoints (:func:`endpoints_from_env`)."""
        env = os.environ if env is None else env
        if not env.get(WORK_DIR_ENV):
            raise ProviderError(f"set {WORK_DIR_ENV} to a directory shared by all runs on these applications")
        return cls(endpoints_from_env(apps, env), env[WORK_DIR_ENV], token=env.get(CONTROL_TOKEN_ENV),
                   control_timeout_s=float(env.get(CONTROL_TIMEOUT_ENV) or CONTROL_TIMEOUT_S), **options)

    async def lease(self, apps: Sequence[str]) -> ControlLease:
        """Lock ``apps`` in name order, then reset them in the order given, each with up to ``RESET_TRIES``
        tries. The locks are released again when a reset fails for good."""
        for app in apps:
            self._check(app)
        locks = AppLocks(self.lock_dir, apps)
        await locks.acquire()
        try:
            status = {}
            async with aiohttp.ClientSession() as http:
                for app in apps:
                    status[app] = await self._reset_with_retries(http, app)
        except BaseException:
            locks.release()
            raise
        return ControlLease(locks, status, _common(status, "env_api"), _common(status, "service_digest"))

    async def restore(self, apps: Sequence[str]) -> None:
        """Reset ``apps`` without keeping them: what a run does once more when it is over."""
        await (await self.lease(apps)).release()

    def _check(self, app: str) -> None:
        if app not in self.endpoints:
            raise ProviderError(f"no endpoint for application {app!r}")
        if app not in self.plans:
            raise ProviderError(f"no reset plan for application {app!r}")

    async def _reset_with_retries(self, http: aiohttp.ClientSession, app: str) -> Mapping[str, Any]:
        for attempt in range(1, RESET_TRIES + 1):
            try:
                return await self._reset(http, self.endpoints[app], self.plans[app])
            except EnvApiMismatch:
                raise
            except (ProviderError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                if attempt == RESET_TRIES:
                    raise ProviderError(f"reset of {app} failed {RESET_TRIES} times: {exc}") from exc
                await asyncio.sleep(RESET_RETRY_S)
        raise AssertionError("unreachable")

    async def _reset(self, http: aiohttp.ClientSession, endpoint: AppEndpoint, plan: ResetPlan) -> Mapping[str, Any]:
        """One reset: the request, the service's readiness, then the application's readiness from here."""
        params = {PUBLIC_URL: endpoint.url, **{name: _param(endpoint, name) for name in plan.params}}
        answer = await self._control(http, "POST", endpoint.control_url + "/reset",
                                     plan.control_timeout_s or self.control_timeout_s, {"params": params})
        self._check_service(endpoint.app, answer)
        self._store_outputs(endpoint.app, plan, answer.get("outputs") or {})
        status = await self._wait_service(http, endpoint)
        for step in plan.steps:
            await self._wait(http, endpoint, step)
        return status

    def _check_service(self, app: str, answer: Mapping[str, Any], digest: bool = False) -> None:
        """Refuse an environment service whose interface version, or source digest, is not the one this code
        and the environment package in use expect. The error is not retried."""
        reported = answer.get("env_api")
        if self.expected_env_api is not None and reported != self.expected_env_api:
            raise EnvApiMismatch(f"{app}: the environment package declares interface version "
                                 f"{self.expected_env_api!r} but the running image reports {reported!r}; "
                                 f"deploy the images of this package again")
        if reported is None or str(reported) not in SUPPORTED_ENV_API:
            raise EnvApiMismatch(f"{app}: the image's environment service has interface version {reported!r}; "
                                 f"this version of duplexcua supports {', '.join(SUPPORTED_ENV_API)}. Use the "
                                 f"environment package that matches this version")
        if digest and self.expected_service_digest is not None and \
                answer.get("service_digest") != self.expected_service_digest:
            raise EnvApiMismatch(f"{app}: the running image was built from another version of the environment "
                                 f"service ({answer.get('service_digest')!r}) than the environment package "
                                 f"records ({self.expected_service_digest!r}); deploy the images of this "
                                 f"package again")

    def _store_outputs(self, app: str, plan: ResetPlan, outputs: Mapping[str, Any]) -> None:
        """Write the values the reset returned for the final-state checks. Nothing of them is logged."""
        for name, relative in plan.outputs.items():
            value = outputs.get(name)
            if not isinstance(value, str) or not value or "\n" in value:
                raise ProviderError(f"{app}: the reset did not return {name!r}")
            target = self.work_dir / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{os.getpid()}")
            try:
                with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
                    handle.write(value + "\n")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)

    async def _wait_service(self, http: aiohttp.ClientSession, endpoint: AppEndpoint) -> Mapping[str, Any]:
        """Poll the service's status until it reports ready; returns that status."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SERVICE_READY_TIMEOUT_S
        while True:
            status = await self._control(http, "GET", endpoint.control_url + "/status", PROBE_TIMEOUT_S)
            self._check_service(endpoint.app, status, digest=True)
            if status.get("ready"):
                return status
            if loop.time() >= deadline:
                raise ProviderError(f"{endpoint.app}: its environment service reports not ready after "
                                    f"{SERVICE_READY_TIMEOUT_S:g} s")
            await asyncio.sleep(SERVICE_POLL_S)

    async def _control(self, http: aiohttp.ClientSession, method: str, url: str, timeout_s: float,
                       body: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        """One request to an environment service; anything but status 200 with a JSON object is an error
        that quotes the answer."""
        headers = {SERVICE_TOKEN_HEADER: self.token} if self.token else {}
        async with http.request(method, url, headers=headers, json=body,
                                timeout=aiohttp.ClientTimeout(total=timeout_s)) as response:
            text = await response.text()
            if response.status != 200:
                raise ProviderError(f"[control] {method} {url} -> HTTP {response.status}: {text}")
            try:
                answer = await response.json(content_type=None)
            except ValueError:
                answer = None
            if not isinstance(answer, dict):
                raise ProviderError(f"[control] {method} {url} did not answer with a JSON object")
            return answer

    async def _wait(self, http: aiohttp.ClientSession, endpoint: AppEndpoint, step: Ready) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + step.timeout_s
        while True:
            for probe in step.probes:
                if not await self._probe(http, endpoint, probe):
                    break
            else:
                return
            if loop.time() >= deadline:
                raise ProviderError(f"{endpoint.app}: {_describe(probe)} not ready after {step.timeout_s:g} s")
            await asyncio.sleep(step.poll_s)

    async def _probe(self, http: aiohttp.ClientSession, endpoint: AppEndpoint, probe: Probe) -> bool:
        if isinstance(probe, ImapGreeting):
            return await _imap_greets(urlsplit(endpoint.url).hostname, int(_param(endpoint, "imap_port")),
                                      probe.timeout_s)
        return await _http_ok(http, endpoint, probe)


def _param(endpoint: AppEndpoint, name: str) -> str:
    if name not in endpoint.params:
        raise ProviderError(f"{endpoint.app}: set {ENV_PREFIX}{endpoint.app.upper()}_{name.upper()}")
    return endpoint.params[name]


def _fill(template: str, endpoint: AppEndpoint) -> str:
    """``template`` with every ``{name}`` replaced by the endpoint's parameter of that name."""
    return re.sub(r"\{(\w+)\}", lambda match: _param(endpoint, match[1]), template)


def _describe(probe: Probe) -> str:
    return f"{probe.method} {probe.path}" if isinstance(probe, Http) else "IMAP"


def _common(status: Mapping[str, Mapping[str, Any]], key: str) -> str | None:
    """The value every application reports for ``key``, None when they differ or none reports it."""
    values = {info.get(key) for info in status.values()}
    value = values.pop() if len(values) == 1 else None
    return value if isinstance(value, str) else None


async def _http_ok(http: aiohttp.ClientSession, endpoint: AppEndpoint, probe: Http) -> bool:
    base = endpoint.url
    if probe.port:
        base = f"http://{urlsplit(endpoint.url).hostname}:{_param(endpoint, probe.port)}"
    headers = dict(probe.headers)
    if probe.bearer:
        headers["Authorization"] = "Bearer " + _fill(probe.bearer, endpoint)
    auth = aiohttp.BasicAuth(*(_fill(part, endpoint) for part in probe.basic)) if probe.basic else None
    form = {key: _fill(value, endpoint) for key, value in probe.form.items()} if probe.form else None
    try:
        async with http.request(probe.method, base + _fill(probe.path, endpoint), headers=headers, auth=auth,
                                data=form, allow_redirects=False,
                                timeout=aiohttp.ClientTimeout(total=PROBE_TIMEOUT_S)) as response:
            if response.status not in probe.ok if probe.ok is not None else response.status >= 400:
                return False
            if probe.contains is None:
                return True
            return _fill(probe.contains, endpoint) in await response.text(errors="replace")
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def _imap_greets(host: str | None, port: int, timeout_s: float) -> bool:
    async def greeting() -> bytes:
        reader, writer = await asyncio.open_connection(host, port)
        try:
            return await reader.readline()
        finally:
            writer.close()

    try:
        return (await asyncio.wait_for(greeting(), timeout_s)).startswith(b"* OK")
    except (OSError, asyncio.TimeoutError):
        return False
