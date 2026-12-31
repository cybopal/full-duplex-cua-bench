"""What the Web applications need from a host, and what the host has: Docker, ports, networks, disk, memory.

The needs are read from the environment package where it states them (compose files, recorded image sizes); the
constants cover a host that has no package yet, and what no file states. Every ``docker`` command goes through a
``run(args, capture=True)`` function, which tests replace.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import re
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from duplexcua.envs.web.deployment import (APP_NETWORK_PREFIX, BASE_PORT, ISOLATED_APP, ISOLATED_MIN_ENGINE,
                                           LOOPBACK, PORT_BLOCK, app_variables, bridge_gateway, compose_path)

from .errors import UserError

GB = 1e9
DATASET_BYTES = 1.3 * GB
PACKAGE_BYTES = 9 * GB       # images.tar and the small files
IMAGES_BYTES = 30 * GB       # all images once loaded
CONTAINERS_BYTES = 5 * GB    # volumes and writable layers of running applications
SERVICES, NETWORKS = 35, 17  # of all fifteen applications
# No minimum has been measured. The estimate: an idle service of this kind rarely needs less than a quarter of a
# gigabyte, and a trial adds a Chromium, its tool server and the benchmark itself.
SERVICE_MEMORY_BYTES, TRIAL_MEMORY_BYTES = 0.25 * GB, 2 * GB
# Docker's built-in address pools, when the daemon configures none.
DEFAULT_POOLS = tuple([(f"172.{n}.0.0/16", 16) for n in range(17, 32)] + [("192.168.0.0/16", 20)])

DockerRun = Callable[..., str]
COMMAND_ERRORS = (OSError, subprocess.SubprocessError)


def version_of(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(part or 0) for part in match.groups()) if match else None


def engine_version(run: DockerRun) -> str:
    """The version of the Docker Engine; raises one of ``COMMAND_ERRORS`` when it cannot be reached."""
    return run(["docker", "version", "--format", "{{.Server.Version}}"], capture=True).strip()


ROOTLESS = "this Docker runs in rootless mode, which the Web suite does not support"
ROOTLESS_FIX = ("Use a Docker daemon that runs as root, for example with `docker context use default` or "
                "DOCKER_HOST=unix:///var/run/docker.sock. A rootless daemon gives every published port the "
                "loopback address, so the applications cannot be published the way the suite needs.")


def rootless(run: DockerRun) -> bool:
    """Whether the Docker daemon runs in rootless mode. False when it does not say."""
    try:
        options = json.loads(run(["docker", "info", "--format", "{{json .SecurityOptions}}"], capture=True))
    except (*COMMAND_ERRORS, ValueError):
        return False
    return any(str(option).split(",", 1)[0] == "name=rootless" for option in options or [])


# ------------------------------------------------------------------------------------------- ports
def published_ports(compose_dir: Path, apps: Sequence[str], base_port: int) -> dict[int, str]:
    """``{host port: application}`` a deployment of ``apps`` from ``base_port`` on publishes."""
    out = {}
    for index, app in enumerate(apps):
        text = compose_path(compose_dir, app).read_text(encoding="utf-8")
        for name, value in app_variables(app, "", LOOPBACK, base_port + index * PORT_BLOCK).items():
            if name.endswith("PORT") and re.search(rf"\$\{{{name}\b", text):
                out[int(value)] = app
    return out


def busy(ports: Iterable[int], addresses: Sequence[str]) -> list[int]:
    """The ports another program listens on, on any of the addresses."""
    taken = []
    for port in ports:
        for address in addresses:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind((address, port))
                except OSError as exc:
                    if exc.errno == errno.EADDRINUSE:
                        taken.append(port)
                        break
    return taken


def host_addresses(run: DockerRun) -> list[str]:
    """The addresses the applications are published on."""
    try:
        return [LOOPBACK, bridge_gateway(run)]
    except (*COMMAND_ERRORS, ValueError, KeyError):
        return [LOOPBACK]


def other_base_port(compose_dir: Path, apps: Sequence[str], base_port: int, addresses: Sequence[str]) -> int | None:
    """The next base port, in steps of 1000, from which every port is free."""
    for start in range(base_port + 1000, 65536 - PORT_BLOCK * len(apps), 1000):
        if not busy(published_ports(compose_dir, apps, start), addresses):
            return start
    return None


# ------------------------------------------------------------------------------------------- networks
def compose_facts(compose_dir: Path, apps: Sequence[str]) -> tuple[int, int]:
    """``(services, networks)`` that ``apps`` start."""
    import yaml

    services = networks = 0
    for app in apps:
        document = yaml.safe_load(compose_path(compose_dir, app).read_text(encoding="utf-8"))
        services += len(document["services"])
        networks += len(document.get("networks") or {"default": None})
    return services, networks


def docker_networks(run: DockerRun) -> list[ipaddress.IPv4Network]:
    """The IPv4 ranges of the networks Docker has."""
    ids = run(["docker", "network", "ls", "--quiet"], capture=True).split()
    records = json.loads(run(["docker", "network", "inspect", *ids], capture=True)) if ids else []
    ranges = [ipaddress.ip_network(config["Subnet"]) for record in records
              for config in (record.get("IPAM") or {}).get("Config") or [] if config.get("Subnet")]
    return [r for r in ranges if r.version == 4]


def address_pools(run: DockerRun) -> list[tuple[ipaddress.IPv4Network, int]]:
    """The pools Docker takes the range of a new network from: ``(range, prefix length of one network)``."""
    configured = json.loads(run(["docker", "info", "--format", "{{json .DefaultAddressPools}}"], capture=True) or "null")
    pools = [(p["Base"], p["Size"]) for p in configured or []] or DEFAULT_POOLS
    return [(network, size) for base, size in pools
            if (network := ipaddress.ip_network(base, strict=False)).version == 4]


def free_networks(pools: Sequence[tuple[ipaddress.IPv4Network, int]], used: Sequence[ipaddress.IPv4Network],
                  enough: int) -> int:
    """How many further networks the pools can give, counted up to ``enough``."""
    count = 0
    for pool, size in pools:
        for candidate in pool.subnets(new_prefix=size):
            if count >= enough:
                return count
            count += not any(candidate.overlaps(network) for network in used)
    return count


def subnet_problem(subnet: ipaddress.IPv4Network, n_apps: int, used: Sequence[ipaddress.IPv4Network]) -> str | None:
    """Why a ``--subnet`` cannot carry a deployment."""
    if subnet.prefixlen > APP_NETWORK_PREFIX - (n_apps - 1).bit_length():
        return f"{subnet} is too small for {n_apps} applications (a /{APP_NETWORK_PREFIX} each)"
    clash = next((network for network in used if network.overlaps(subnet)), None)
    return f"{subnet} overlaps the Docker network {clash}" if clash else None


# ------------------------------------------------------------------------------------------- disk and memory
def existing_parent(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def recorded_image_sizes(package: Any) -> dict[str, int]:
    """``{image id: size}`` of a package's images, from its ``BUILD.json``; empty when it has none."""
    try:
        built = json.loads((package.root / "BUILD.json").read_bytes())["images"]
        return {str(row["id"]): int(row["size"]) for row in built.values()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def images_to_load(package: Any, run: DockerRun) -> float:
    """Bytes the package's images still need in Docker. Layers that images share are recorded with each of them, so
    the recorded sizes are capped by what all images take together."""
    pairs = list(package.images.values())
    try:
        present = set(run(["docker", "image", "ls", "--all", "--no-trunc", "--quiet"], capture=True).split())
    except COMMAND_ERRORS:
        present = set()
    missing = [pair for pair in pairs if not present.intersection(pair)]
    if not missing:
        return 0.0
    sizes = recorded_image_sizes(package)
    recorded = [next((sizes[i] for i in pair if i in sizes), None) for pair in missing]
    if None in recorded:
        return IMAGES_BYTES * len(missing) / len(pairs)
    return min(IMAGES_BYTES, float(sum(recorded)))


@dataclass(frozen=True)
class DiskNeed:
    """Bytes something still to be done will write below ``path``."""

    what: str
    path: Path
    size: float


def by_filesystem(needs: Sequence[DiskNeed]) -> list[tuple[Path, list[DiskNeed]]]:
    """The needs grouped by the file system they fall on, each with one directory of it."""
    groups: dict[int, tuple[Path, list[DiskNeed]]] = {}
    for need in needs:
        directory = existing_parent(need.path)
        groups.setdefault(directory.stat().st_dev, (directory, []))[1].append(need)
    return list(groups.values())


def memory_bytes() -> int:
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


# ------------------------------------------------------------------------------------------- before a deployment
def preflight(package: Any, apps: Sequence[str], base_port: int | None, run: DockerRun, command: str) -> None:
    """Raise :class:`UserError` for what would make a deployment of ``apps`` fail, before anything is written or
    started. ``command``: the command a hint about an option is added to."""
    try:
        engine = engine_version(run)
    except COMMAND_ERRORS:
        raise UserError("Docker cannot be reached: it is not installed, not running, or this user may not use it",
                        "Start it (for example: sudo systemctl start docker) and check with: docker version") from None
    if rootless(run):
        raise UserError(ROOTLESS, ROOTLESS_FIX)
    version = version_of(engine)
    if ISOLATED_APP in apps and version is not None and version[0] < ISOLATED_MIN_ENGINE:
        raise UserError(f"{ISOLATED_APP} needs Docker Engine {ISOLATED_MIN_ENGINE} or newer (this is {engine})",
                        "Update Docker Engine, or leave the application out. Check the host with: duplexcua doctor")
    base_port, addresses = base_port or BASE_PORT, host_addresses(run)
    ports = published_ports(package.compose_dir, apps, base_port)
    taken = busy(ports, addresses)
    if taken:
        other = other_base_port(package.compose_dir, apps, base_port, addresses)
        raise UserError(f"port {taken[0]}, which {ports[taken[0]]} needs, is already in use on this host"
                        + (f" ({len(taken)} ports in all)" if len(taken) > 1 else ""),
                        f"Use another range: {command} --base-port {other or 'PORT'}")
