"""``duplexcua doctor``: check that this host can run a suite with a model, and say what to fix."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from duplexcua.runner import model_profile
from duplexcua.runner.plan import DATASET_RECORD, dataset_identity, subsets
from duplexcua.tasks import DATA_ENV, Dataset, data_root

from . import host, judge as judge_checks
from .env import parse_subnet, require_web
from .errors import UserError
from .hub import SUMS_FILE, file_sha256, repair_command

OK, WARN, FAIL = "ok", "warning", "FAIL"
MIN_ENGINE = host.ISOLATED_MIN_ENGINE
MIN_COMPOSE = (2, 24, 4)
ARCHITECTURES = ("x86_64", "amd64")
QUICKSTART = "quickstart"


@dataclass(frozen=True)
class Check:
    """One finding. ``fix`` says what to do about a warning or a failure."""

    name: str
    status: str
    detail: str
    fix: str | None = None


def host_checks(system: str | None = None, machine: str | None = None) -> list[Check]:
    system, machine = system or platform.system(), machine or platform.machine()
    good = system == "Linux" and machine.lower() in ARCHITECTURES
    return [Check("host", OK if good else FAIL, f"{system} {machine}",
                  None if good else "The Web applications run as linux/amd64 containers: use a Linux amd64 host.")]


def docker_checks(run: Callable[..., str]) -> list[Check]:
    """Docker Engine and Docker Compose, asked through ``run(args, capture=True)``."""
    out = []
    try:
        engine = host.engine_version(run)
    except host.COMMAND_ERRORS:
        return [Check("docker", FAIL, "the Docker daemon cannot be reached",
                      f"Install Docker Engine {MIN_ENGINE} or newer, start it (for example: sudo systemctl start docker), "
                      f"and make sure this user may run `docker version`.")]
    version = host.version_of(engine)
    if host.rootless(run):
        out.append(Check("docker", FAIL, f"Docker Engine {engine}: {host.ROOTLESS}", host.ROOTLESS_FIX))
    elif version is None or version[0] < MIN_ENGINE:
        out.append(Check("docker", FAIL, f"Docker Engine {engine or 'of unknown version'}",
                         f"Update Docker Engine to {MIN_ENGINE} or newer: the network isolation of Nextcloud needs it. To "
                         f"run without Nextcloud, start the other applications with `duplexcua env up web --apps ...`."))
    else:
        out.append(Check("docker", OK, f"Docker Engine {engine}"))
    try:
        text = run(["docker", "compose", "version", "--short"], capture=True).strip()
    except (OSError, subprocess.SubprocessError):
        text = ""
    version = host.version_of(text)
    needed = ".".join(map(str, MIN_COMPOSE))
    if version is None:
        out.append(Check("compose", FAIL, "Docker Compose is not installed", f"Install Docker Compose {needed} or newer."))
    elif version < MIN_COMPOSE:
        out.append(Check("compose", FAIL, f"Docker Compose {text}", f"Update Docker Compose to {needed} or newer."))
    else:
        out.append(Check("compose", OK, f"Docker Compose {text}"))
    return out


def disk_checks(needs: Sequence[host.DiskNeed], usage: Callable[[str], Any] = shutil.disk_usage) -> list[Check]:
    """Free space against what is still to be downloaded, loaded and written, per file system."""
    out = []
    for directory, group in host.by_filesystem(needs):
        free, wanted = usage(str(directory)).free, sum(need.size for need in group)
        parts = ", ".join(f"{need.what} {need.size / host.GB:.1f}" for need in group)
        detail = f"{free / host.GB:.0f} GB free at {directory}; still needed: about {wanted / host.GB:.0f} GB ({parts})"
        out.append(Check("disk", OK, detail) if free >= wanted else Check(
            "disk", FAIL, detail, "Free some space, or put the parts on another disk: $DUPLEXCUA_ENV_DIR for the package, "
                                  "$DUPLEXCUA_DATA for the dataset, data-root in /etc/docker/daemon.json for Docker."))
    return out


def disk_needs(package: Any, data: Path, env: Path, dataset_present: bool, deployed: bool,
               run: Callable[..., str]) -> list[host.DiskNeed]:
    """What this host still has to store before a run of all applications."""
    needs = [] if dataset_present else [host.DiskNeed("dataset", data, host.DATASET_BYTES)]
    if package is None:
        needs.append(host.DiskNeed("environment package", env, host.PACKAGE_BYTES))
    try:
        docker_root = Path(run(["docker", "info", "--format", "{{.DockerRootDir}}"], capture=True).strip() or "/")
    except host.COMMAND_ERRORS:
        docker_root = Path("/var/lib/docker")
    images = host.IMAGES_BYTES if package is None else host.images_to_load(package, run)
    if images:
        needs.append(host.DiskNeed("images in Docker", docker_root, images))
    if not deployed:
        needs.append(host.DiskNeed("running applications", docker_root, host.CONTAINERS_BYTES))
    return needs


def memory_check(services: int, total: int | None = None) -> Check:
    total = host.memory_bytes() if total is None else total
    needed = services * host.SERVICE_MEMORY_BYTES + host.TRIAL_MEMORY_BYTES
    detail = (f"{total / host.GB:.0f} GB; all applications at once ({services} services) and one trial need an estimated "
              f"{needed / host.GB:.0f} GB or more (not measured)")
    if total >= needed:
        return Check("memory", OK, detail)
    return Check("memory", WARN, detail, "Run fewer applications at a time: `duplexcua env up web --apps ...`, or select "
                                         "tasks with --tasks app:NAME.")


def network_checks(package: Any, base_port: int | None, subnet: ipaddress.IPv4Network | None,
                   run: Callable[..., str]) -> list[Check]:
    """Whether a deployment of all applications finds free ports and address ranges."""
    apps = package.apps if package is not None else ()
    out = []
    base_port = base_port or host.BASE_PORT
    if package is not None:
        addresses = host.host_addresses(run)
        ports = host.published_ports(package.compose_dir, apps, base_port)
        taken = host.busy(ports, addresses)
        if taken:
            other = host.other_base_port(package.compose_dir, apps, base_port, addresses)
            out.append(Check("ports", FAIL, f"in use: {', '.join(f'{p} ({ports[p]})' for p in taken[:5])}"
                             + (f" and {len(taken) - 5} more" if len(taken) > 5 else ""),
                             f"Use another range: add --base-port {other or 'PORT'} to `duplexcua run` or `duplexcua env up`."))
        else:
            out.append(Check("ports", OK, f"{len(ports)} ports from {base_port} on are free"))
    n_apps, wanted = (len(apps), host.compose_facts(package.compose_dir, apps)[1]) if package else (15, host.NETWORKS)
    try:
        used = host.docker_networks(run)
        if subnet is not None:
            problem = host.subnet_problem(subnet, n_apps, used)
            out.append(Check("networks", FAIL, problem, "Choose another private range, a /22 for all applications.")
                       if problem else Check("networks", OK, f"{subnet} is free for {n_apps} applications"))
        else:
            free = host.free_networks(host.address_pools(run), used, wanted)
            out.append(Check("networks", OK, f"Docker has address ranges for the {wanted} networks of all applications")
                       if free >= wanted else
                       Check("networks", FAIL, f"Docker has address ranges for {free} more networks; all applications use "
                                               f"{wanted}",
                             "Give the applications a range of their own: add --subnet with a free private /22 (for example "
                             "10.200.0.0/22) to `duplexcua run` or `duplexcua env up`, or remove unused networks with "
                             "`docker network prune`."))
    except (*host.COMMAND_ERRORS, ValueError, KeyError) as exc:
        out.append(Check("networks", WARN, f"Docker's networks could not be read ({type(exc).__name__})",
                         "Check `docker network ls`."))
    return out


def requirement_checks(data: str | None, env_root: str | None, base_port: int | None, subnet: str | None,
                       run: Callable[..., str]) -> list[Check]:
    """Disk, memory, ports and networks for a deployment of all applications."""
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.package import PackageError, env_dir

    try:
        package = web.registered_package(env_root)
    except PackageError:
        package = None
    try:
        deployed = web.load_deployment(env_root) is not None
    except web.DeploymentError:
        deployed = False
    root = data_root(data)
    present = any((root / "tasks").glob("*/*.jsonl"))
    services = host.compose_facts(package.compose_dir, package.apps)[0] if package else host.SERVICES
    out = disk_checks(disk_needs(package, root, env_dir(env_root), present, deployed, run)) + [memory_check(services)]
    if deployed:  # it holds its ports and networks already
        return out
    try:
        return out + network_checks(package, base_port, parse_subnet(subnet), run)
    except UserError as exc:
        return out + [Check("networks", FAIL, str(exc))]


def dataset_checks(suite: str, data: str | None = None, revision: str | None = None) -> list[Check]:
    root = data_root(data)
    try:
        receipt = json.loads((root / DATASET_RECORD).read_bytes())
    except (OSError, ValueError):
        receipt = {}
    if revision:
        receipt = {"revision": revision}
    repair = repair_command("duplexcua fetch", receipt, directory=data)
    languages = sorted(p.stem for p in (root / "tasks" / suite).glob("*.jsonl"))
    if not languages:
        return [Check("dataset", FAIL, f"no {suite} items in {root}",
                      f"Fetch the dataset with `{repair}` (or point ${DATA_ENV} / --data at it).")]
    identity = dataset_identity(root)
    sums = root / SUMS_FILE
    if identity["sha256sums_sha256"] and (not sums.is_file() or file_sha256(sums) != identity["sha256sums_sha256"]):
        return [Check("dataset", FAIL, f"{root} was changed after it was fetched", f"Fetch it again with: {repair}")]
    label = identity["revision"] or "unrecorded"
    commit = f" ({identity['commit'][:12]})" if identity["commit"] else ""
    out = []
    if revision is not None and revision not in (identity["revision"], identity["commit"]):
        out.append(Check("dataset", FAIL, f"{root} holds revision {label}{commit}, not {revision}",
                         f"Fetch it with: {repair}"))
    elif identity["verified"] is not True:
        out.append(Check("dataset", WARN, f"{root} ({', '.join(languages)}); origin not verified",
                         "Fetch the dataset with `duplexcua fetch` so that its revision and checksums are "
                         "recorded with every run."))
    else:
        out.append(Check("dataset", OK, f"{root} ({', '.join(languages)}); revision {label}{commit}, verified"))
    try:
        named = subsets(Dataset(root), suite)
    except ValueError as exc:
        return out + [Check("subsets", FAIL, str(exc), "Fetch the dataset again.")]
    if QUICKSTART not in named:
        hint = ("List macOS items with: uv run duplexcua tasks list --suite macos" if suite == "macos" else
                "Select tasks another way, for example --tasks app:gitea or --tasks all.")
        out.append(Check("subsets", WARN, f"this dataset defines no {QUICKSTART!r} subset", hint))
    return out


def environment_checks(env_root: str | None = None, which: Callable[[str], str | None] = shutil.which) -> list[Check]:
    """The environment package, the deployment record, and the browser a Web trial runs in."""
    from duplexcua.envs.web import suite as web
    from duplexcua.envs.web.browser import CHROME_ENV, chrome_path
    from duplexcua.envs.web.browser_container import host_browser_requested
    from duplexcua.envs.web.package import PackageError
    from duplexcua.envs.web.provider import SUPPORTED_ENV_API
    from duplexcua.envs.web.tools import SERVER_COMMAND

    out = []
    package = None
    repair = repair_command("duplexcua env pull web", web.package_source(env_root), directory=env_root)
    try:
        package = web.registered_package(env_root)
    except PackageError as exc:
        out.append(Check("environment", FAIL, str(exc).split(". ")[0], f"Get it with: {repair}"))
    else:
        if package.env_api not in SUPPORTED_ENV_API:
            out.append(Check("environment", FAIL, f"{package.root}: interface version {package.env_api}",
                             f"This version of duplexcua supports {', '.join(SUPPORTED_ENV_API)}: get the matching "
                             f"package with `duplexcua env pull web`."))
        elif not package.archive.is_file():
            out.append(Check("environment", FAIL, f"{package.archive} is missing", f"Get it again with: {repair}"))
        elif web.package_source(env_root).get("verified") is not True:
            out.append(Check("environment", WARN, f"{package.root}: the image archive was not verified",
                             f"Verify it with: duplexcua env pull web --from {package.root}"))
        else:
            out.append(Check("environment", OK, f"{package.root}: interface version {package.env_api}, "
                             f"{len(package.apps)} applications, verified"))
    try:
        deployment = web.load_deployment(env_root)
    except web.DeploymentError as exc:
        out.append(Check("deployment", FAIL, str(exc), "Clear the record with: duplexcua env down web --force"))
    else:
        out.append(Check("deployment", OK, f"up: {', '.join(deployment.apps)}" if deployment else
                         "not deployed (`duplexcua run` deploys what it needs and takes it down afterwards)"))
    if package is not None and package.browser_variable and not host_browser_requested():
        out.append(Check("browser", OK, "runs in a container of the package's browser image"))
        return out
    if package is None and not host_browser_requested():
        out.append(Check("browser", WARN, "not checked: it comes with the environment package",
                         "Get the package with: duplexcua env pull web"))
        return out
    chrome = chrome_path()
    if os.path.isfile(chrome) and os.access(chrome, os.X_OK):
        out.append(Check("browser", OK, f"Chromium at {chrome}"))
    else:
        out.append(Check("browser", FAIL, f"no Chromium at {chrome}",
                         f"Set {CHROME_ENV} to a Chromium executable (`playwright install chromium` installs "
                         f"one), or unset it to use the environment package's browser image."))
    server = which(SERVER_COMMAND)
    out.append(Check("browser tools", OK, f"{SERVER_COMMAND} at {server}") if server else
               Check("browser tools", FAIL, f"{SERVER_COMMAND} is not on PATH",
                     "Install it with `npm install -g @playwright/mcp` (needs Node.js 20 or newer)."))
    return out


def model_checks(path: str, probe: bool = True, handshake: Callable[..., Any] | None = None,
                 *, suite: str = "web", verbose: bool = False) -> list[Check]:
    """The model profile, its credentials and, with ``probe``, one protocol handshake. With ``verbose``, a
    refused handshake is reported with the server's own answer."""
    try:
        profile = model_profile.load_model_profile(path)
    except model_profile.ProfileError as exc:
        return [Check("model profile", FAIL, str(exc), "See docs/models.md for the fields of a model profile.")]
    out = [Check("model profile", OK, f"{profile.name}: protocol {profile.protocol}, model {profile.model}")]
    out += [Check("model profile", WARN, warning) for warning in profile.warnings]
    variable, is_set, named = model_profile.credential(profile)
    if variable and not is_set:
        if named:
            return out + [Check("model key", FAIL, f"${variable} is not set",
                                f"Export the API key of your model: export {variable}=...")]
        out.append(Check("model key", WARN, f"${variable} is not set",
                         "This protocol reads its key from that variable when the endpoint needs one."))
    elif variable:
        out.append(Check("model key", OK, f"${variable} is set"))
    if suite == "macos":
        from duplexcua.envs.macos.profile import MACOS_PROFILE
        from duplexcua.runner.link import LocalVoiceLink

        try:
            LocalVoiceLink.validate_audio(profile.create_session().info, MACOS_PROFILE.audio)
        except (ValueError, RuntimeError, ImportError) as exc:
            return out + [Check("model audio", FAIL, str(exc), "Use a protocol supported by the macOS audio engine.")]
    if not probe:
        return out
    if profile.warnings:
        return out + [Check("model endpoint", WARN, "not contacted: the profile points at a placeholder host")]
    if handshake is None:
        from .probe import handshake
    result = asyncio.run(handshake(profile, verbose=True) if verbose else handshake(profile))
    if result["ok"]:
        # the address as the profile gives it: a session may add the model to it as a query
        address = profile.fields.get("endpoint") or str(result["endpoint"]).split("?", 1)[0]
        out.append(Check("model endpoint", OK, f"session configured at {address} (model {result['model']})"))
        return out
    message, hint = result["error"], ("Check the endpoint, the model id and the key in the profile; charges may "
                                      "apply to a successful handshake.")
    if result.get("server_text"):
        message += f"; {result['server_text']}"
    elif result.get("refused") and verbose:
        message += "; the server gave no reason"
    elif result.get("refused"):
        hint += (" Run again with --verbose to see the reason the server gave; it may name your account, so read "
                 "it before you share the output.")
    out.append(Check("model endpoint", FAIL, message, hint))
    return out


def judge_check(path: str | None, probe: bool = True) -> Check:
    """The judge profile, its key and, with ``probe``, one harmless question."""
    if path is None:
        return Check("judge", WARN, "not checked",
                     "Pass --judge JUDGE.yaml to check yours. Unanswered judge questions leave the report incomplete.")
    try:
        config = model_profile.load_judge(path)
    except model_profile.ProfileError as exc:
        return Check("judge", FAIL, str(exc), "See docs/scoring.md for the fields of a judge profile.")
    if config.mode != "live":
        return Check("judge", WARN, f"mode {config.mode}: no new question will be answered",
                     "Pass a judge profile with mode live to check a judge.")
    problem = judge_checks.setup_problem(config) or (judge_checks.probe(config) if probe else None)
    if problem:
        return Check("judge", FAIL, problem[0], problem[1] + ".")
    return Check("judge", OK, f"{config.model} " + (f"answered at {config.base_url}" if probe else "is configured; not contacted"))


def macos_coverage(data):
    from duplexcua.api import SuiteUnavailable
    from .tasks import select_items

    try:
        dataset = Dataset(data)
        total = len(dataset.cards("macos", "en"))
        count = len(select_items(dataset, "macos", "en", "supported"))
    except (ValueError, SuiteUnavailable, OSError) as exc:
        return Check("runtime", FAIL, str(exc), "Fetch a dataset with macOS setup plans.")
    return Check("runtime", OK if count == total else WARN, f"{count}/{total} items have supported setups",
                 "Use --tasks supported to run this subset.")


def macos_checks(env_root: str | None) -> list[Check]:
    from duplexcua.envs.macos import image
    from duplexcua.envs.macos.service import check_guest

    checks = []
    errors = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
    try:
        image.check_host(Path.home())
    except errors as exc:
        return [Check("host", FAIL, str(exc), "Use the dedicated Mac described in docs/environments/macos.md.")]
    checks.append(Check("host", OK, "Apple silicon, macOS 26 or later, APFS, Lume 0.9.0"))
    try:
        provider, digest = image.deployed(env_root)
    except errors as exc:
        return checks + [Check("deployment", FAIL, str(exc), "Prepare a seed with duplexcua env up macos.")]
    checks.append(Check("deployment", OK, f"{provider.seed}, service {digest}"))
    try:
        provider.recover()
        guest = asyncio.run(check_guest(provider, digest))
    except errors as exc:
        checks.append(Check("guest", FAIL, str(exc), "Check guest login, accessibility and application monitoring."))
    else:
        checks.append(Check("guest", OK, f"macOS {guest['os']}, Python {guest['python']}, AX, "
                                         f"eslogger, launch detected by {guest['detector']}"))
    return checks


def doctor(suite: str | None, *, model: str | None = None, data: str | None = None, revision: str | None = None,
           env_root: str | None = None, probe: bool = True, run: Callable[..., str] | None = None,
           handshake: Callable[..., Any] | None = None, judge: str | None = None, base_port: int | None = None,
           subnet: str | None = None, verbose: bool = False) -> list[Check]:
    """Every check for running ``suite`` on this host. Without a suite: the model and judge profiles that were
    given, and nothing about the host; without those either, the Web suite."""
    if suite is None and (model is not None or judge is not None):
        checks = model_checks(model, probe, handshake, suite="", verbose=verbose) if model is not None else []
        return checks + ([judge_check(judge, probe)] if judge is not None else [])
    suite = suite or "web"
    checks = [Check("python", OK if sys.version_info >= (3, 12) else FAIL, platform.python_version(),
                    None if sys.version_info >= (3, 12) else "Use Python 3.12 or newer.")]
    if suite == "macos":
        checks += macos_checks(env_root) + dataset_checks(suite, data, revision)
        checks.append(macos_coverage(data))
    else:
        require_web(suite)
        from duplexcua.envs.web.deployment import run_command

        run = run or run_command
        checks += host_checks() + docker_checks(run) + requirement_checks(data, env_root, base_port, subnet, run)
        checks += dataset_checks(suite, data, revision) + environment_checks(env_root)
    if model is not None:
        checks += model_checks(model, probe, handshake, suite=suite, verbose=verbose)
    else:
        checks.append(Check("model profile", WARN, "not checked", "Pass --model MODEL.yaml to check your model."))
    return checks + [judge_check(judge, probe)]


def format_checks(checks: Sequence[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = []
    for c in checks:
        lines.append(f"{c.status:<8} {c.name:<{width}}  {c.detail}")
        if c.fix and c.status != OK:
            lines.append(f"{'':<8} {'':<{width}}  -> {c.fix}")
    failed = sum(c.status == FAIL for c in checks)
    warned = sum(c.status == WARN for c in checks)
    lines.append("")
    summary = "This host is ready." if not failed else "Fix the failures before running."
    lines.append(f"{failed} failure(s), {warned} warning(s). {summary}")
    return "\n".join(lines)
