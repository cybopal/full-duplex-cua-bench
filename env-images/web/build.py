#!/usr/bin/env python3
"""Build the Web environment package from an existing set of application images.

The application images are not rebuilt and their seeded data is not touched: every image of the new package is
derived FROM the image the input lock file pins by digest, with one added layer that holds the environment
service (``service/``), the settings that start it, and labels that record the interface version and the
content hash of the service source. The browser image is derived the same way from the pinned evaluation
image and gets ``browser/``.

A derived image inherits the metadata of its base. When the archive is written, settings of the earlier service,
labels of earlier builds and remarks in the image history are left out of every image's configuration
(:func:`clean_config`); layers are copied as they are. The images are then loaded from the archive, so the local
images are the ones the package pins. Without the archive (``--no-archive``, for development) this step is skipped.

    python3 env-images/web/build.py --from OLD_BUNDLE --out PACKAGE [--apps a,b] [--no-archive]

``OLD_BUNDLE`` holds the input lock file (``BROWSER_IMAGES.json``: image variable -> [descriptor digest, image
id]); its images must be loaded in the local Docker daemon. ``PACKAGE`` receives::

    ENV_PACKAGE.json            the lock file: interface version, service digest, images, checksums
    images.tar                  every image, saved by id
    compose/<app>/docker-compose.yml
    provision/<app>/...         inputs for applications that are installed on the user's host
    THIRD_PARTY_NOTICES.md, third_party/    the notices of the software in the images

Needs Python 3.10+, Docker with BuildKit, and nothing else. Nothing is pushed anywhere.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_API = "1"
FORMAT = 1
SERVICE_DIRS = ("service", "browser")  # the source the service digest covers
SERVICE_HOME = "/opt/duplexcua/env-service"
BROWSER_HOME = "/opt/duplexcua/browser"
INPUT_LOCK = "BROWSER_IMAGES.json"
INPUT_IMAGE = re.compile(r"FDCUA_(\w+)_IMAGE")  # image variables of the input lock file
INPUT_BROWSER = "FDCUA_IMAGE"  # the evaluation image: base of the browser image
INPUT_SETTINGS = ("SEED_DIRS", "READY_PORT", "STOP_SIGNAL", "STOP_TIMEOUT", "RUN_AS")  # FDCUA_<name> in a base image
INPUT_SERVICE = re.compile(r"/opt/fdcua/control\w*\.py")  # the service entrypoint of a base image
NOTICES = (HERE / "THIRD_PARTY_NOTICES.md", HERE / "third_party")
IMAGE_PREFIX = "DUPLEXCUA_IMAGE_"
BROWSER = "BROWSER"
SETTING_PREFIX = "DUPLEXCUA_SERVICE_"
LABEL = "org.duplexcua."
REPOSITORY = "duplexcua-web-"
PLATFORM = ("linux", "amd64")
SKIP = ("__pycache__", ".DS_Store")
STALE_ENV = re.compile(r"FDCUA_\w+|FDBENCH_CHROME|FDBENCH_VAD_PYLIB")  # read by the earlier service or launcher only
STALE_LABEL = "org.fdcua."
REMARK = re.compile(r"Internal derivative\b.*", re.S)  # a remark of an earlier build in the image history
REMARK_NOW = "Derived image: some of the upstream project's test material was left out"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def run(*args: str, data: bytes | None = None, capture: bool = True) -> str:
    done = subprocess.run(list(args), input=data, check=True, stdout=subprocess.PIPE if capture else sys.stderr)
    return (done.stdout or b"").decode()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def source_files(*directories: str) -> list[Path]:
    return sorted(path for name in directories for path in (HERE / name).rglob("*")
                  if path.is_file() and not set(path.parts).intersection(SKIP) and path.suffix != ".pyc")


def service_digest() -> str:
    """The content hash of the environment-service source: sha256 over ``<relative path>\\0<sha256>\\n`` of
    every file below ``service/`` and ``browser/``, in path order."""
    digest = hashlib.sha256()
    for path in source_files(*SERVICE_DIRS):
        digest.update(path.relative_to(HERE).as_posix().encode() + b"\0" + sha256(path).encode() + b"\n")
    return digest.hexdigest()


def context(dockerfile: str, trees: dict[str, str], files: dict[str, bytes]) -> bytes:
    """A build context as a tar archive: ``Dockerfile``, the source directories ``trees`` (name here -> name in
    the context) and ``files``. Everything belongs to root; scripts keep their executable bit."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        def add(name: str, data: bytes, mode: int = 0o644) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))

        add("Dockerfile", dockerfile.encode())
        for name, data in files.items():
            add(name, data)
        for source, target in trees.items():
            directories = {target}
            for path in source_files(source):
                relative = path.relative_to(HERE / source)
                directories.update(f"{target}/{parent.as_posix()}" for parent in relative.parents if parent.parts)
            for directory in sorted(directories):
                info = tarfile.TarInfo(directory)
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
            for path in source_files(source):
                executable = path.stat().st_mode & 0o100
                add(f"{target}/{path.relative_to(HERE / source).as_posix()}", path.read_bytes(),
                    0o755 if executable else 0o644)
    return stream.getvalue()


def instruction(keyword: str, value: list[str] | None) -> list[str]:
    return [f"{keyword} {json.dumps(value)}"] if value else []


def quoted(pairs: dict[str, str]) -> str:
    return " ".join(f"{name}={json.dumps(value).replace('$', chr(92) + '$')}" for name, value in sorted(pairs.items()))


def dockerfile(name: str, base: dict, reference: str, from_name: str, table: dict, digest: str) -> tuple[str, dict[str, str]]:
    """The Dockerfile that derives image ``name`` from the image ``reference`` (its inspection is ``base``;
    ``from_name`` is a local tag of it, because a build cannot start from a bare digest), and the source
    directories its build context needs."""
    config = base["Config"]
    spec = table["images"].get(name, {})
    entrypoint, command = config.get("Entrypoint") or [], config.get("Cmd") or []
    labels = {LABEL + "env-api": ENV_API, LABEL + "service-digest": digest, LABEL + "suite": "web",
              LABEL + "image": name.lower().replace("_", "-"), LABEL + "base": reference}
    lines = [f"FROM {from_name}"]
    trees: dict[str, str] = {}
    user = config.get("User") or ""
    if name == BROWSER:
        trees["browser"] = "browser"
        lines += [f"COPY browser/ {BROWSER_HOME}/", f"COPY DIGEST {BROWSER_HOME}/DIGEST",
                  "ENV DUPLEXCUA_BROWSER_CHROME=/usr/bin/chromium",
                  *instruction("ENTRYPOINT", ["python3", f"{BROWSER_HOME}/serve.py"]), "CMD []"]
        labels[LABEL + "env-service"] = "browser"
    else:
        managed = len(entrypoint) >= 3 and entrypoint[0] == "python3" and INPUT_SERVICE.fullmatch(entrypoint[1]) \
            and entrypoint[2] == "--"
        mode = spec.get("mode") or ("managed" if managed else None)
        if mode is None:
            labels[LABEL + "env-service"] = "none"
        else:
            trees["service"] = "service"
            settings = {key: value for key, value in (item.split("=", 1) for item in config.get("Env") or [])
                        if key.startswith("FDCUA_") and key[6:] in INPUT_SETTINGS}
            env = {SETTING_PREFIX + key[6:]: value for key, value in settings.items()}
            if SETTING_PREFIX + "SEED_DIRS" in env:
                env[SETTING_PREFIX + "SEED_ROOT"] = table["seed_root"]
            if spec.get("hook"):
                env[SETTING_PREFIX + "HOOK"] = spec["hook"]
            env.update({SETTING_PREFIX + key: value for key, value in spec.get("env", {}).items()})
            lines += [f"COPY service/ {SERVICE_HOME}/", f"COPY DIGEST {SERVICE_HOME}/DIGEST"]
            lines += [f"COPY service/{source} {target}" for source, target in spec.get("install", {}).items()]
            lines += ["USER 0:0"] if user else []
            lines.append(f"RUN --network=none rm -f {' '.join(table['remove'])}")
            lines += [f"USER {user}"] if user else []
            lines.append(f"ENV {quoted(env)}")
            if mode == "managed":
                lines += instruction("ENTRYPOINT", ["python3", f"{SERVICE_HOME}/service.py", "--", *entrypoint[3:]])
                lines += instruction("CMD", command)  # a new ENTRYPOINT clears the inherited CMD
                lines.append("EXPOSE 8877")
            elif mode == "follower":
                lines += instruction("ENTRYPOINT", [*spec["entrypoint"], *entrypoint])
                lines += instruction("CMD", command)
                lines.append("EXPOSE 8877")
            elif mode != "supervised":  # supervised: the image's own supervisor starts the service
                raise ValueError(f"{name}: unknown mode {mode!r}")
            labels[LABEL + "env-service"] = spec.get("hook") or mode
    lines.append(f"LABEL {quoted(labels)}")
    return "\n".join(lines) + "\n", trees


def image_name(variable: str) -> str | None:
    if variable == INPUT_BROWSER:
        return BROWSER
    match = INPUT_IMAGE.fullmatch(variable)
    return match[1] if match else None


def archive_pairs(path: Path) -> dict[str, str]:
    """``{descriptor digest: image id}`` of the images in a ``docker image save`` archive."""
    pairs = {}
    with tarfile.open(path, "r:") as tar:
        def blob(digest: str) -> dict:
            return json.load(tar.extractfile("blobs/sha256/" + digest[7:]))

        for item in json.load(tar.extractfile("index.json"))["manifests"]:
            document = blob(item["digest"])
            if "manifests" in document:
                document, = [blob(m["digest"]) for m in document["manifests"]
                             if m.get("platform", {}).get("os") != "unknown"]
            pairs[item["digest"]] = document["config"]["digest"]
    return pairs


def clean_config(config: dict) -> dict:
    """An image configuration without what only earlier builds used: their service settings, labels and history
    remarks. What the application or the environment service reads stays."""
    settings = dict(config["config"])
    settings["Env"] = [item for item in settings.get("Env") or [] if not STALE_ENV.fullmatch(item.split("=", 1)[0])]
    settings["Labels"] = {key: value for key, value in (settings.get("Labels") or {}).items()
                          if not key.startswith(STALE_LABEL)}
    history = [{key: REMARK.sub(REMARK_NOW, value) if isinstance(value, str) else value for key, value in step.items()}
               for step in config.get("history") or []]
    return {**config, "config": settings, "history": history}


def clean_archive(source: Path, target: Path) -> dict[str, str]:
    """Copy the ``docker image save`` archive ``source`` to ``target`` with every configuration cleaned
    (:func:`clean_config`). Returns ``{image digest in source: image digest in target}``."""
    renamed, blobs = {}, {}

    def store(document: dict) -> tuple[str, int]:
        data = json.dumps(document, separators=(",", ":")).encode()
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs["blobs/sha256/" + digest[7:]] = data
        return digest, len(data)

    with tarfile.open(source, "r:") as tar, tarfile.open(target, "w") as out:
        def blob(digest: str) -> dict:
            return json.load(tar.extractfile("blobs/sha256/" + digest[7:]))

        index = json.load(tar.extractfile("index.json"))
        dropped, manifests, legacy = {"index.json", "manifest.json"}, [], []
        for item in index["manifests"]:
            manifest = blob(item["digest"])
            if manifest.get("mediaType") != OCI_MANIFEST:
                raise ValueError(f"{item['digest']}: not a single-platform image")
            old = manifest["config"]["digest"]
            config, size = store(clean_config(blob(old)))
            digest, length = store({**manifest, "config": {**manifest["config"], "digest": config, "size": size}})
            manifests.append({"mediaType": OCI_MANIFEST, "digest": digest, "size": length,
                              "annotations": {"config.digest": config}})
            legacy.append({"Config": "blobs/sha256/" + config[7:], "RepoTags": None,
                           "Layers": ["blobs/sha256/" + layer["digest"][7:] for layer in manifest["layers"]]})
            dropped.update("blobs/sha256/" + name[7:] for name in (item["digest"], old))
            renamed[item["digest"]] = digest
        for member in tar:
            if member.name not in dropped:
                out.addfile(member, tar.extractfile(member) if member.isfile() else None)
        blobs["index.json"] = json.dumps({**index, "manifests": manifests}).encode()
        blobs["manifest.json"] = json.dumps(legacy).encode()
        for name, data in blobs.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o444
            out.addfile(info, io.BytesIO(data))
    return renamed


def compose_images(app: str) -> set[str]:
    text = (HERE / "compose" / app / "docker-compose.yml").read_text()
    return set(re.findall(r"image: \$\{" + IMAGE_PREFIX + r"(\w+):-", text))


def copy_notices(out: Path) -> list[str]:
    """Put the licence notices of the software in the images into the package."""
    for path in NOTICES:
        if path.is_dir():
            shutil.copytree(path, out / path.name, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.py", *SKIP))
        else:
            shutil.copyfile(path, out / path.name)
    return [path.name for path in NOTICES]


def provision_inputs(source: Path, out: Path) -> dict:
    """Copy the inputs of every recipe below ``provision/`` from the input bundle into the package and
    return the lock entry ``{app: {"recipe_sha256", "files": {name: sha256}}}``."""
    entries = {}
    for recipe_path in sorted((HERE / "provision").glob("*/recipe.json")):
        app = recipe_path.parent.name
        recipe = json.loads(recipe_path.read_text())
        target = out / "provision" / app
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(recipe_path, target / "recipe.json")
        files = {}
        for name, origin in recipe["inputs"].items():
            shutil.copyfile(source / origin, target / name)
            files[name] = sha256(target / name)
        entries[app] = {"recipe_sha256": sha256(target / "recipe.json"), "files": files,
                        "images": [IMAGE_PREFIX + name for name in recipe["images"]]}
    return entries


def build(source: Path, out: Path, apps: list[str] | None, archive: bool, tag: str) -> dict:
    lock_in = json.loads((source / INPUT_LOCK).read_text())
    table = json.loads((HERE / "images.json").read_text())
    digest = service_digest()
    all_apps = sorted(path.parent.name for path in (HERE / "compose").glob("*/docker-compose.yml"))
    apps = apps or all_apps
    wanted = set().union(*(compose_images(app) for app in apps)) | {BROWSER}
    out.mkdir(parents=True, exist_ok=True)
    built: dict[str, dict] = {}
    for variable, (reference, _) in sorted(lock_in["images"].items()):
        name = image_name(variable)
        if name is None or name not in wanted:
            continue
        base, = json.loads(run("docker", "image", "inspect", reference))
        if (base["Os"], base["Architecture"]) != PLATFORM:
            raise ValueError(f"{variable}: not a linux/amd64 image")
        repository = REPOSITORY + name.lower().replace("_", "-")
        from_name = f"{repository}:base"  # stays: removing the only name of an image would remove the image
        run("docker", "image", "tag", reference, from_name)
        text, trees = dockerfile(name, base, reference, from_name, table, digest)
        print(f"Building {repository}:{tag} from {reference[:19]}", file=sys.stderr, flush=True)
        run("docker", "build", "--pull=false", "--platform", "/".join(PLATFORM), "--provenance=false", "--quiet",
            "-t", f"{repository}:{tag}", "-", data=context(text, trees, {"DIGEST": (digest + "\n").encode()}), capture=False)
        image, = json.loads(run("docker", "image", "inspect", f"{repository}:{tag}"))
        built[name] = {"id": image["Id"], "tag": f"{repository}:{tag}", "base": reference, "size": image["Size"]}
    missing = wanted - set(built)
    if missing:
        raise ValueError(f"the input lock file has no image for: {', '.join(sorted(missing))}")
    lock = {"format": FORMAT, "suite": "web", "env_api": ENV_API, "service_sha256": digest, "apps": apps,
            "browser": IMAGE_PREFIX + BROWSER,
            "images": {IMAGE_PREFIX + name: [row["id"], row["id"]] for name, row in sorted(built.items())},
            "derived_from": {IMAGE_PREFIX + name: row["base"] for name, row in sorted(built.items())},
            "input_lock_sha256": sha256(source / INPUT_LOCK),
            "images_sha256": "0" * 64}  # replaced when the archive is written
    shutil.copytree(HERE / "compose", out / "compose", dirs_exist_ok=True)
    for stale in set(all_apps) - set(apps):
        shutil.rmtree(out / "compose" / stale, ignore_errors=True)
    lock["notices"] = copy_notices(out)
    provision = {app: entry for app, entry in provision_inputs(source, out).items() if app in apps}
    if provision:
        lock["provision"] = provision
    if archive:
        target = out / "images.tar"
        print(f"Saving {len(built)} images to {target}", file=sys.stderr, flush=True)
        raw = out / "images.raw.tar"
        try:
            run("docker", "image", "save", "-o", str(raw), *sorted(row["id"] for row in built.values()))
            renamed = clean_archive(raw, target)
        finally:
            raw.unlink(missing_ok=True)
        run("docker", "image", "load", "-i", str(target), capture=False)
        for name, row in built.items():
            row["id"] = renamed[row["id"]]
            run("docker", "image", "tag", row["id"], row["tag"])
            lock["images"][IMAGE_PREFIX + name] = [row["id"], row["id"]]
        pairs = archive_pairs(target)
        by_id = {}
        for descriptor, config in pairs.items():
            by_id[descriptor] = by_id[config] = [descriptor, config]
        for variable, pin in lock["images"].items():
            lock["images"][variable] = by_id[pin[1]]
        lock["images_sha256"] = sha256(target)
    (out / "ENV_PACKAGE.json").write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n")
    (out / "BUILD.json").write_text(json.dumps({"images": built}, indent=1, sort_keys=True) + "\n")
    return lock


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--from", dest="source", type=Path, help="directory with the input lock file")
    parser.add_argument("--out", type=Path, help="package directory to write")
    parser.add_argument("--apps", help="comma-separated applications (default: all)")
    parser.add_argument("--tag", default="v" + ENV_API, help="tag of the local images (default: v%s)" % ENV_API)
    parser.add_argument("--no-archive", action="store_true", help="build and lock the images, do not save images.tar")
    parser.add_argument("--digest", action="store_true", help="print the service digest and exit")
    args = parser.parse_args()
    if args.digest:
        print(service_digest())
        return
    if not args.source or not args.out:
        parser.error("--from and --out are required")
    lock = build(args.source, args.out, args.apps.split(",") if args.apps else None, not args.no_archive, args.tag)
    print(json.dumps({key: lock.get(key) for key in ("env_api", "service_sha256", "images_sha256")}, indent=1))


if __name__ == "__main__":
    main()
