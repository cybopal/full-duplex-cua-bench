"""``duplexcua env``: get, verify, deploy, check and take down the environment of a suite."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .errors import UserError
from .host import preflight
from .hub import SUMS_FILE, Hub, HuggingFaceHub, repair_command, verify_sums

WEB_REVISION = "7d269862b280a05545009a244bdb0439be61a4ea"
ENV_REPOS = {"web": "cybopal/full-duplex-cua-bench-browser-docker"}
SUITES = ("web", "macos")
# What running the suite takes, with the notices that belong to it. The package's repository also holds the source
# code of the applications, which nothing here reads.
RUNTIME_FILES = ("ENV_PACKAGE.json", "images.tar", "BUILD.json", "compose/*", "provision/*", "third_party/*", "*.md",
                 "LICENSE", "DATASET_LICENSE", SUMS_FILE)
SOURCE_ARCHIVE = "browser-sources.tar"
STATUS_TIMEOUT_S = 3
PACKAGE_DIR = "package"  # below the suite's environment directory: where a downloaded package is kept


def require_web(suite: str) -> None:
    """Reject Web-only deployment operations for other platforms."""
    if suite not in SUITES:
        raise UserError(f"unknown suite {suite!r}; suites: {', '.join(SUITES)}")
    if suite == "macos":
        raise UserError("this command applies to Web deployments only",
                        "Each macOS trial uses a disposable clone. Check the seed with duplexcua doctor --suite macos.")


def require_linux(action: str) -> None:
    if sys.platform != "linux":
        raise UserError(f"{action} needs a Linux Docker host (this is {sys.platform})",
                        "The Web applications run as linux/amd64 containers. Run this command on a Linux "
                        "amd64 machine with Docker and Docker Compose 2.24.4 or newer.")


def parse_apps(value: str | None, known: Sequence[str]) -> list[str]:
    """The applications of an ``--apps`` argument (comma separated; nothing or ``all``: every one)."""
    if value in (None, "", "all"):
        return list(known)
    apps = [a.strip() for a in value.split(",") if a.strip()]
    unknown = sorted(set(apps) - set(known))
    if unknown or len(set(apps)) != len(apps) or not apps:
        raise UserError(f"--apps: unknown or repeated application(s): {', '.join(unknown) or value}",
                        f"Applications of this package: {', '.join(known)}")
    return apps


def parse_local_images(values: Sequence[str]) -> dict[str, str]:
    out = {}
    for value in values:
        name, separator, image = value.partition("=")
        if not separator or not name or not image:
            raise UserError(f"--local-image {value!r}: expected VARIABLE=sha256:<image id>")
        out[name] = image
    return out


def parse_subnet(value: str | None) -> ipaddress.IPv4Network | None:
    try:
        return ipaddress.IPv4Network(value) if value else None
    except ValueError:
        raise UserError(f"--subnet {value!r}: not an IPv4 network such as 10.200.0.0/22") from None


def pull(suite: str, *, source: str | None = None, compose_dir: str | None = None, repo: str | None = None,
         revision: str | None = None, env_root: str | None = None, verify: bool = True, hub: Hub | None = None,
         with_sources: bool = False, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Obtain the environment package (download it, or use the directory ``source``), verify it and record
    where it is. With Web, ``with_sources`` includes the application sources. Returns a summary."""
    if suite == "macos":
        from duplexcua.envs.macos import image

        if with_sources:
            raise UserError("--with-sources is only available for Web")
        if compose_dir or not verify:
            raise UserError("macOS requires archive verification and has no compose directory")
        if source:
            root = Path(source).expanduser().resolve()
            origin = {"source": "directory"}
        else:
            repo, revision = repo or image.REPO, revision or image.REVISION
            root = image.directory(env_root) / PACKAGE_DIR
            root.mkdir(parents=True, exist_ok=True)
            log(f"Downloading {repo} at {revision} to {root} (about 23 GB)")
            commit = (hub or HuggingFaceHub()).download(repo, revision, root)
            origin = {"source": "hub", "repo": repo, "revision": revision, "commit": commit}
        try:
            return image.register(root, origin, env_root)
        except (ValueError, OSError) as exc:
            raise UserError(str(exc)) from None

    require_web(suite)
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.package import open_package, verify_package

    origin: dict[str, Any]
    if source is not None:
        if with_sources:
            raise UserError("--with-sources selects what is downloaded; it cannot be combined with --from")
        root = Path(source).expanduser().resolve()
        if not root.is_dir():
            raise UserError(f"--from {source}: not a directory")
        origin = {"source": "directory"}
    else:
        repo = repo or ENV_REPOS[suite]
        revision = revision or (WEB_REVISION if repo == ENV_REPOS[suite] else "main")
        root = web.suite_dir(env_root) / PACKAGE_DIR
        root.mkdir(parents=True, exist_ok=True)
        only = RUNTIME_FILES + ((SOURCE_ARCHIVE,) if with_sources else ())
        log(f"Downloading {repo} (revision {revision}) to {root}: about {22 if with_sources else 9} GB")
        commit = (hub or HuggingFaceHub()).download(repo, revision, root, only)
        if with_sources:
            log(f"The source archive is {root / SOURCE_ARCHIVE}; third_party/SOURCES.md has its checksum and content")
        origin = {"source": "hub", "repo": repo, "revision": revision, "commit": commit}
        if (root / SUMS_FILE).is_file():
            sums = verify_sums(root, only=only)
            if not sums.ok:
                raise UserError(f"{len(sums.missing)} file(s) missing and {len(sums.mismatched)} changed in {root}",
                                "Repair the download by running the command again: " + repair_command(
                                    "duplexcua env pull web", origin, directory=env_root, with_sources=with_sources))
    package = open_package(root, compose_dir)
    if verify:
        log("Verifying the image archive against the lock file (reads the whole archive)")
    verify_package(package, archive=verify)
    web.register_package(root, compose_dir, {**origin, "verified": verify}, env_root)
    return {"root": str(root), **package.identity(), "hub_commit": origin.get("commit"), "apps": list(package.apps),
            "provision": list(package.provision), "verified": verify}


def up(suite: str, *, apps: str | None = None, base_port: int | None = None, subnet: str | None = None,
       local_images: Sequence[str] = (), env_root: str | None = None, verify: bool = True, run: Any = None,
       wait: Any = None, log: Callable[[str], None] = print, seed_config: str | None = None) -> dict[str, Any]:
    """Deploy the applications and record the deployment."""
    if suite == "macos":
        from duplexcua.envs.macos import image

        if apps or base_port is not None or subnet or local_images or not verify:
            raise UserError("macOS uses a complete verified image with its own NAT network")
        try:
            return image.prepare(env_root, existing=seed_config)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            raise UserError(f"could not prepare the macOS seed ({exc})") from None
    if seed_config:
        raise UserError("--seed-config applies to the macOS suite")
    require_web(suite)
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.deployment import BASE_PORT, run_command
    from duplexcua.envs.web.package import PackageError

    if run is None:
        require_linux("deploying the applications")
    package = web.registered_package(env_root)
    selected = parse_apps(apps, package.apps)
    network = parse_subnet(subnet)
    preflight(package, selected, base_port, run or run_command, f"duplexcua env up {suite}")
    try:
        deployment = web.deploy(package, selected, env_root=env_root, base_port=base_port or BASE_PORT,
                                subnet=network, local_images=parse_local_images(local_images),
                                run=run or run_command, verify=verify, wait=wait)
    except subprocess.CalledProcessError as exc:
        raise UserError(f"a Docker command failed with status {exc.returncode}: {' '.join(map(str, exc.cmd[:4]))} ...",
                        "Its output is above. Nothing was left running. Check the host with: duplexcua doctor") from None
    except subprocess.TimeoutExpired as exc:
        raise UserError(f"a Docker command did not finish in {exc.timeout:g} s: {' '.join(map(str, exc.cmd[:4]))} ...",
                        "Nothing was left running.") from None
    except (PackageError, web.DeploymentError):
        raise
    except (RuntimeError, TimeoutError, ValueError, OSError) as exc:
        raise UserError(f"the applications could not be started: {exc}", "Nothing was left running.") from None
    log(f"{len(selected)} application(s) are up")
    return describe(deployment)


def describe(deployment: Any) -> dict[str, Any]:
    return {"apps": {app: endpoint.url for app, endpoint in deployment.deployed.endpoints.items()},
            "started_utc": deployment.started_utc, "work_dir": str(deployment.work_dir),
            "package": dict(deployment.package)}


def down(suite: str, *, env_root: str | None = None, force: bool = False, run: Any = None) -> list[str]:
    """Take the recorded deployment down. Returns the applications taken down."""
    require_web(suite)
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.deployment import run_command

    return web.teardown(env_root, run or run_command, force)


def control_status(url: str, token: str) -> dict[str, Any] | None:
    """The answer of an environment service's ``/status``, None when it cannot be reached."""
    from duplexcua.envs.web.image_names import SERVICE_TOKEN_HEADER

    request = urllib.request.Request(url + "/status", headers={SERVICE_TOKEN_HEADER: token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=STATUS_TIMEOUT_S) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def status(suite: str, *, env_root: str | None = None,
           probe: Callable[[str, str], Mapping[str, Any] | None] = control_status) -> dict[str, Any]:
    """What is on this host: the package and the deployment, with the state of every environment service."""
    if suite == "macos":
        return macos_status(env_root)
    require_web(suite)
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.package import PackageError

    out: dict[str, Any] = {"suite": suite, "directory": str(web.suite_dir(env_root)), "package": None,
                           "deployment": None}
    try:
        package = web.registered_package(env_root)
        out["package"] = {"root": str(package.root), **package.identity(), "apps": list(package.apps)}
    except PackageError as exc:
        out["package_error"] = str(exc)
    deployment = web.load_deployment(env_root)
    if deployment is not None:
        apps = {}
        for app, endpoint in deployment.deployed.endpoints.items():
            answer = probe(endpoint.control_url, deployment.deployed.token)
            apps[app] = {"url": endpoint.url, "state": "unreachable" if answer is None
                         else "ready" if answer.get("ready") else "not ready",
                         "env_api": (answer or {}).get("env_api")}
        out["deployment"] = {"started_utc": deployment.started_utc, "apps": apps}
    return out


def macos_status(env_root: str | None = None) -> dict[str, Any]:
    """The verified archive and the prepared seed of this host. Reads the two records; the seed is then checked
    as a run checks it (stopped, service of this checkout), without starting a virtual machine."""
    from duplexcua.envs.macos import image

    folder = image.directory(env_root)
    out: dict[str, Any] = {"suite": "macos", "directory": str(folder), "package": None, "deployment": None}

    def record(name: str) -> dict[str, Any] | None:
        try:
            return json.loads((folder / name).read_bytes())
        except (OSError, ValueError):
            return None

    package, deployment = record("package.json"), record("deployment.json")
    if package:
        out["package"] = {"archive": package.get("archive"), "sha256": package.get("sha256")}
    if deployment:
        try:
            image.verified_deployment(env_root)
            state = "ready"
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            state = f"not usable: {exc}"
        out["deployment"] = {"seed": deployment.get("seed"), "service_digest": deployment.get("service_digest"),
                             "origin": deployment.get("origin"), "state": state}
    return out


def reset(suite: str, *, apps: str | None = None, env_root: str | None = None, runtime: Any = None,
          log: Callable[[str], None] = print) -> dict[str, float]:
    """Restore the seeded state of deployed applications, one after another: the same lock and reset a trial
    performs. Returns the seconds each took."""
    require_web(suite)
    from duplexcua.envs.web import suite as web

    deployment = web.load_deployment(env_root)
    if deployment is None and runtime is None:
        raise UserError("nothing is deployed", "Deploy the applications with: duplexcua env up web")
    runtime = runtime or web.WebRuntime(deployment)
    selected = parse_apps(apps, list(runtime.deployment.apps))
    seconds = {}
    for app in selected:
        started = time.monotonic()
        try:
            asyncio.run(runtime.restore([app]))
        except runtime.fatal as exc:
            raise UserError(f"{app}: the reset failed: {exc}",
                            "Check the application's containers with `docker ps` and its logs with `docker logs`.") from None
        seconds[app] = round(time.monotonic() - started, 1)
        log(f"{app}: reset in {seconds[app]} s")
    return seconds


def format_status(info: Mapping[str, Any]) -> str:
    lines = [f"Environment directory: {info['directory']}"]
    package = info.get("package")
    if info["suite"] == "macos":
        lines.append(f"Archive: {package['archive']}\n  sha256 {package['sha256']}" if package else
                     "Archive: none (get it with `duplexcua env pull macos`; not needed for a seed prepared "
                     "with --seed-config)")
        seed = info.get("deployment")
        lines.append(f"Seed: {seed['seed']}, {seed['state']}\n  service sha256 {seed['service_digest']}" if seed
                     else "Seed: none (prepare one with `duplexcua env up macos`)")
        return "\n".join(lines)
    if package:
        lines += [f"Package: {package['root']}", f"  interface version {package['env_api']}, "
                  f"{len(package['apps'])} applications", f"  lock sha256 {package['lock_sha256']}"]
    else:
        lines.append(f"Package: none ({info.get('package_error', 'not pulled')})")
    deployment = info.get("deployment")
    if not deployment:
        lines.append("Deployment: none (deploy with `duplexcua env up web`, or let `duplexcua run` deploy)")
    else:
        lines.append(f"Deployment: up since {deployment['started_utc']}")
        width = max(map(len, deployment["apps"]), default=0)
        lines += [f"  {app:<{width}}  {row['state']:<11}  {row['url']}" for app, row in deployment["apps"].items()]
    return "\n".join(lines)
