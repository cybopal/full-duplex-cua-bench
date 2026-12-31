"""The Web environment package: the application images and the browser image, pinned by digest, their compose
files, and what is needed to install an application that is shipped without its software.

A package is a directory, built by ``env-images/web/build.py``::

    ENV_PACKAGE.json     the lock file (below)
    images.tar           every image, saved by id, without tags
    compose/<app>/docker-compose.yml
    provision/<app>/     recipe and inputs of an application that is installed on this host (optional)
    THIRD_PARTY_NOTICES.md, third_party/

    {"format": 1, "suite": "web",
     "env_api": "1",                      interface version of the environment service inside the images
     "service_sha256": "<64 hex>",        content hash of the environment-service source the images were built from
     "apps": ["gitea", ...],
     "images": {"<IMAGE VARIABLE>": ["sha256:<descriptor digest>", "sha256:<image id>"], ...},
     "browser": "<IMAGE VARIABLE>",       the image a trial's browser and browser tools run in
     "images_sha256": "<sha256 of images.tar>",
     "params": {"<app>": {"<name>": "<value>"}},     optional reset-plan parameters of this build
     "provision": {"<app>": {"recipe_sha256": ..., "files": {"<name>": "<sha256>"}, "images": [...]}}}

Verification (:func:`verify_package`) proves that the archive is the one the lock file names and that it
contains exactly the pinned images for ``linux/amd64``; :func:`ensure_images` then makes them available to the
local Docker daemon. Nothing here needs network access. Bundles of the layout that preceded this one
(``BROWSER_IMAGES.json``) carry images without the versioned environment service and are not read.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from duplexcua.envs.web.deployment import COMPOSE_LAYOUT, IMAGE_PREFIX, Run, inventory, run_command

ENV_DIR_ENV = "DUPLEXCUA_ENV_DIR"
DEFAULT_ENV_DIR = "~/.cache/duplexcua/env"
SUITE = "web"
LOCK_FILE, EARLIER_LOCK_FILE, ARCHIVE = "ENV_PACKAGE.json", "BROWSER_IMAGES.json", "images.tar"
COMPOSE_DIR, PROVISION_DIR = "compose", "provision"
TAG_PREFIX = "duplexcua-web-"  # local names of the images: <prefix><image variable>:<12 hex of the id>
FORMAT = 1
PLATFORM = ("linux", "amd64")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CHUNK = 1024 * 1024


class PackageError(ValueError):
    """The environment package is missing, incomplete or not the one its lock file describes."""


def env_dir(path: str | os.PathLike[str] | None = None) -> Path:
    """Where environment packages and deployment state live: the argument, else ``$DUPLEXCUA_ENV_DIR``, else
    the default cache location."""
    return Path(path or os.environ.get(ENV_DIR_ENV) or DEFAULT_ENV_DIR).expanduser()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise PackageError("duplicate key in a package file")
    return out


@dataclass(frozen=True)
class EnvPackage:
    """An opened package: its lock file and where its parts are."""

    root: Path
    layout: str  # "package"
    lock: Mapping[str, Any]
    lock_sha256: str
    compose_dir: Path
    hub_commit: str | None = None

    @property
    def apps(self) -> tuple[str, ...]:
        return tuple(self.lock["apps"])

    @property
    def images(self) -> Mapping[str, Sequence[str]]:
        return self.lock["images"]

    @property
    def archive(self) -> Path:
        return self.root / ARCHIVE

    @property
    def env_api(self) -> str | None:
        return self.lock.get("env_api")

    @property
    def service_sha256(self) -> str | None:
        return self.lock.get("service_sha256")

    @property
    def params(self) -> Mapping[str, Mapping[str, str]]:
        return self.lock.get("params") or {}

    @property
    def browser_variable(self) -> str | None:
        """The image variable of the browser image, None for a package without one."""
        return self.lock.get("browser")

    @property
    def provision(self) -> tuple[str, ...]:
        """Applications whose images in the package are empty runtimes: their software is installed on this
        host from the pinned upstream source (:mod:`duplexcua.envs.web.provision`)."""
        return tuple(self.lock.get("provision") or ())

    def provision_spec(self, app: str) -> Mapping[str, Any]:
        """The lock entry of a provisioned application: ``recipe_sha256``, ``files``, ``images``."""
        return self.lock["provision"][app]

    def provision_dir(self, app: str) -> Path:
        return self.root / PROVISION_DIR / app

    def identity(self) -> dict[str, Any]:
        """What a run records about the package."""
        compose = {p.relative_to(self.compose_dir).as_posix(): file_sha256(p)
                   for p in sorted(self.compose_dir.glob(COMPOSE_LAYOUT.format(app="*")))}
        return {"hub_commit": self.hub_commit, "compose_sha256": compose,
                "suite": SUITE, "layout": self.layout, "lock_sha256": self.lock_sha256,
                "images_sha256": self.lock["images_sha256"], "env_api": self.env_api,
                "service_sha256": self.service_sha256,
                "images": {name: list(pair) for name, pair in sorted(self.images.items())}}


def open_package(root: str | os.PathLike[str], compose_dir: str | os.PathLike[str] | None = None) -> EnvPackage:
    """Read the lock file of the package in ``root`` and check its shape. Raises :class:`PackageError`."""
    root = Path(root).expanduser().resolve()
    if not (root / LOCK_FILE).is_file():
        if (root / EARLIER_LOCK_FILE).is_file():
            raise PackageError(f"{root} is an image bundle of the earlier layout ({EARLIER_LOCK_FILE}): its "
                               f"images have no versioned environment service. Get the current package with: "
                               f"duplexcua env pull web")
        raise PackageError(f"{root} is not an environment package: it has no {LOCK_FILE}. Get the package "
                           f"with: duplexcua env pull web")
    raw = (root / LOCK_FILE).read_bytes()
    try:
        lock = json.loads(raw, object_pairs_hook=_unique)
    except ValueError as exc:
        raise PackageError(f"{root / LOCK_FILE} is not valid JSON: {exc}") from None
    compose = Path(compose_dir).expanduser().resolve() if compose_dir else root / COMPOSE_DIR
    package = EnvPackage(root, "package", lock, hashlib.sha256(raw).hexdigest(), compose)
    _check_lock(package)
    return package


def selection(known: Mapping[str, set[str]], apps: Sequence[str]) -> set[str]:
    """The image variables of ``apps``. Raises :class:`PackageError` for an empty or unknown selection."""
    if not apps or len(set(apps)) != len(apps) or not set(apps) <= known.keys():
        unknown = sorted(set(apps) - known.keys())
        raise PackageError(f"unknown application(s): {', '.join(unknown)}" if unknown
                           else "invalid or empty application selection")
    return set().union(*(known[app] for app in apps))


def _check_lock(package: EnvPackage) -> None:
    lock, where = package.lock, package.root
    if not isinstance(lock, dict) or not isinstance(lock.get("apps"), list) or not isinstance(lock.get("images"), dict):
        raise PackageError(f"{where}: the lock file needs 'apps' and 'images'")
    if not isinstance(lock.get("images_sha256"), str) or not SHA256.fullmatch(lock["images_sha256"]):
        raise PackageError(f"{where}: the lock file needs 'images_sha256'")
    if lock.get("format") != FORMAT or lock.get("suite") != SUITE:
        raise PackageError(f"{where}: unsupported package format {lock.get('format')!r} for suite "
                           f"{lock.get('suite')!r}; update duplexcua or get the matching package")
    if not isinstance(lock.get("env_api"), str) or not lock["env_api"]:
        raise PackageError(f"{where}: the lock file does not record the environment-service interface version")
    if not isinstance(lock.get("service_sha256"), str) or not SHA256.fullmatch(lock["service_sha256"]):
        raise PackageError(f"{where}: the lock file does not record the environment-service content hash")
    if not package.compose_dir.is_dir():
        raise PackageError(f"{where}: the compose files are missing (expected {package.compose_dir}); pass "
                           f"their directory with --compose-dir")
    try:
        known = inventory(package.compose_dir)
    except ValueError as exc:
        raise PackageError(f"{package.compose_dir}: {exc}") from None
    wanted = selection(known, lock["apps"])
    names = set(lock["images"])
    browser = lock.get("browser")
    if browser is not None and (not isinstance(browser, str) or browser in wanted or browser not in names):
        raise PackageError(f"{where}: 'browser' must name a pinned image that no application uses")
    if names != wanted | ({browser} if browser else set()):
        raise PackageError(f"{where}: the lock file must pin exactly the images of its applications")
    pins = list(lock["images"].values())
    if any(not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(i, str) and IMAGE_ID.fullmatch(i)
                                                                   for i in pair) for pair in pins):
        raise PackageError(f"{where}: every image must be pinned as [descriptor digest, image id]")
    if len({pair[1] for pair in pins}) != len(pins):
        raise PackageError(f"{where}: two image variables are pinned to the same image")
    provision = lock.get("provision") or {}
    if not isinstance(provision, dict) or not set(provision) <= set(lock["apps"]):
        raise PackageError(f"{where}: 'provision' must map applications of the package to their recipes")
    for app, entry in provision.items():
        if (not isinstance(entry, dict) or not isinstance(entry.get("files"), dict)
                or not isinstance(entry.get("recipe_sha256"), str)
                or not set(entry.get("images") or ()) <= known[app] or not entry.get("images")):
            raise PackageError(f"{where}: invalid 'provision' entry for {app}")


def archive_ids(path: str | os.PathLike[str]) -> dict[str, str]:
    """``{descriptor digest: image id}`` of every image in a ``docker image save`` archive. Raises
    :class:`PackageError` unless every descriptor matches its digest, every image is ``linux/amd64`` and
    untagged, and the archive's two inventories agree."""
    try:
        with tarfile.open(path, "r:") as tar:
            def read(name: str) -> Any:
                return json.load(tar.extractfile(name), object_pairs_hook=_unique)

            def blob(digest: str) -> Any:
                if not isinstance(digest, str) or not IMAGE_ID.fullmatch(digest):
                    raise PackageError("invalid digest in the image archive")
                data = tar.extractfile("blobs/sha256/" + digest[7:]).read()
                if hashlib.sha256(data).hexdigest() != digest[7:]:
                    raise PackageError("an image descriptor does not match its digest")
                return json.loads(data, object_pairs_hook=_unique)

            legacy = read("manifest.json")
            if any(row.get("RepoTags") for row in legacy) or ("repositories" in tar.getnames()
                                                              and read("repositories")):
                raise PackageError("the image archive carries tags; images must be saved by id")
            pairs = {}
            for item in read("index.json")["manifests"]:
                digest = item["digest"]
                document = blob(digest)
                if "manifests" in document:
                    candidates = [m for m in document["manifests"] if m.get("platform", {}).get("os") != "unknown"]
                    if len(candidates) != 1:
                        raise PackageError("an image in the archive is not single-platform")
                    document = blob(candidates[0]["digest"])
                config = document["config"]["digest"]
                if item.get("annotations", {}) not in ({}, {"config.digest": config}):
                    raise PackageError("unexpected annotations in the image archive")
                meta = blob(config)
                if (meta["os"], meta["architecture"]) != PLATFORM:
                    raise PackageError("the image archive holds an image that is not linux/amd64")
                pairs[digest] = config
            if {row["Config"] for row in legacy} != {"blobs/sha256/" + c[7:] for c in pairs.values()}:
                raise PackageError("the two inventories of the image archive disagree")
            return pairs
    except (tarfile.TarError, KeyError, TypeError, AttributeError, OSError, ValueError) as exc:
        if isinstance(exc, PackageError):
            raise
        raise PackageError(f"{path} is not a readable image archive ({type(exc).__name__}: {exc})") from None


def resolve(pins: Mapping[str, str], pairs: Mapping[str, str]) -> dict[str, list[str]]:
    """Match every pinned image id to its archive entry; the archive must hold exactly the pinned images."""
    result = {}
    for name, pin in pins.items():
        matches = [[digest, config] for digest, config in pairs.items() if pin in (digest, config)]
        if len(matches) != 1:
            raise PackageError(f"the image archive does not hold exactly one image for {name}")
        result[name] = matches[0]
    if {pair[0] for pair in result.values()} != set(pairs) or len(set(pairs.values())) != len(pins):
        raise PackageError("the image archive holds images the lock file does not pin")
    return result


def verify_package(package: EnvPackage, apps: Sequence[str] | None = None, *, archive: bool = True) -> None:
    """Check that the package is complete and is the one its lock file describes; ``apps`` must be part of
    it. ``archive=False`` skips reading ``images.tar`` (its checksum and contents). Raises
    :class:`PackageError`."""
    missing = sorted(set(apps or ()) - set(package.apps))
    if missing:
        raise PackageError(f"this environment package does not contain: {', '.join(missing)}")
    if not archive:
        return
    if not package.archive.is_file():
        raise PackageError(f"{package.archive} is missing; get the package again with: duplexcua env pull web")
    if file_sha256(package.archive) != package.lock["images_sha256"]:
        raise PackageError(f"{package.archive} does not match the checksum in the lock file: the download is "
                           f"incomplete or was changed. Get the package again with: duplexcua env pull web")
    pins = {name: pair[0] for name, pair in package.images.items()}
    if resolve(pins, archive_ids(package.archive)) != {k: list(v) for k, v in package.images.items()}:
        raise PackageError("the image ids in the lock file disagree with the image archive")


def app_images(package: EnvPackage, apps: Sequence[str], browser: bool = True) -> dict[str, list[str]]:
    """``{image variable: [descriptor digest, image id]}`` for the images ``apps`` need and, with ``browser``,
    the browser image of the package."""
    names = selection(inventory(package.compose_dir), list(apps))
    if browser and package.browser_variable:
        names = names | {package.browser_variable}
    return {name: list(package.images[name]) for name in sorted(names)}


def local_images(ids: Sequence[str], run: Run = run_command) -> set[str]:
    """Which of the image ids the local Docker daemon has. Raises :class:`PackageError` for an image of
    another platform and when the daemon cannot be asked."""
    try:
        listed = run(["docker", "image", "ls", "--all", "--no-trunc", "--quiet"], capture=True).split()
        wanted = set(ids).intersection(listed)
        records = json.loads(run(["docker", "image", "inspect", *sorted(wanted)], capture=True)) if wanted else []
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PackageError(f"Docker could not be asked for its images; check that the daemon is running and that you "
                           f"may use it ({type(exc).__name__}: {exc})") from None
    found = set()
    for image in records:
        if image["Id"] not in wanted or (image["Os"], image["Architecture"]) != PLATFORM:
            raise PackageError("unexpected image or platform (the environment needs linux/amd64)")
        found.add(image["Id"])
    return found


def ensure_images(package: EnvPackage, apps: Sequence[str], run: Run = run_command,
                  local: Mapping[str, str] | None = None) -> dict[str, str]:
    """Make the images of ``apps`` and the browser image available to Docker and return ``{image variable:
    local image id}``.

    Images are loaded from the package archive only when some are missing. ``local`` replaces the package's
    image for a variable by a local image id; it is required for the image variables of an application the
    package ships as an empty runtime (:attr:`EnvPackage.provision`), where it names the images the
    provisioning step created on this host.
    """
    local = dict(local or {})
    pairs = app_images(package, apps)
    unknown = sorted(set(local) - set(pairs))
    if unknown:
        raise PackageError(f"--local-image names image variable(s) the selected applications do not use: "
                           f"{', '.join(unknown)}")
    if any(not IMAGE_ID.fullmatch(value) for value in local.values()):
        raise PackageError("--local-image takes VARIABLE=sha256:<64 hex digits>, the full id of a local image")
    for app in package.provision:
        missing = sorted(set(package.provision_spec(app)["images"]) - set(local)) if app in apps else []
        if missing:
            raise PackageError(f"{app} is shipped as an empty runtime and was not installed on this host yet "
                               f"(missing local images for {', '.join(missing)})")
    pairs = {name: pair for name, pair in pairs.items() if name not in local}

    def available() -> dict[str, str]:
        have = local_images([i for pair in pairs.values() for i in pair] + list(local.values()), run)
        refs = {name: next(i for i in pair if i in have) for name, pair in pairs.items() if have.intersection(pair)}
        refs.update({name: value for name, value in local.items() if value in have})
        return refs

    found = available()
    if len(found) != len(pairs) + len(local) and pairs:
        if not package.archive.is_file():
            raise PackageError(f"{package.archive} is missing; get the package again with: duplexcua env pull web")
        run(["docker", "image", "load", "-i", str(package.archive)])
        found = available()
    if len(found) != len(pairs) + len(local):
        missing = sorted((set(pairs) | set(local)) - set(found))
        raise PackageError(f"Docker does not have the image(s) for: {', '.join(missing)}")
    name_images(package, run)
    return found


def image_name(variable: str, image: str) -> str:
    """The local name of a package image: ``duplexcua-web-gitea:0123456789ab``."""
    return f"{TAG_PREFIX}{variable.removeprefix(IMAGE_PREFIX).lower().replace('_', '-')}:{image.split(':')[-1][:12]}"


def name_images(package: EnvPackage, run: Run = run_command) -> None:
    """Give every package image that Docker has a local name. The archive carries the images without names, and
    Docker removes unnamed images that no container uses on ``docker image prune``. Containers are still started
    from the image id, so a name never decides which image runs. A daemon that refuses is left as it is."""
    try:
        listed = set(run(["docker", "image", "ls", "--all", "--no-trunc", "--quiet"], capture=True).split())
        named = set(run(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"], capture=True).split())
        for variable, pair in sorted(package.images.items()):
            image = next((i for i in pair if i in listed), None)
            if image and image_name(variable, image) not in named:
                run(["docker", "image", "tag", image, image_name(variable, image)], capture=True)
    except (OSError, subprocess.SubprocessError):
        return
