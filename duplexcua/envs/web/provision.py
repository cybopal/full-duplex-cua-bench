"""Install an application that the environment package ships without its software.

A package may carry an application as empty runtime images plus a recipe (``provision/<app>/recipe.json``)
and seed scripts. The software itself is then downloaded on the user's host from the upstream source the
recipe pins by SHA-256, installed in disposable containers without network access, filled by the package's
seed scripts, and stored as local images on top of the runtime images. This runs once per host and package;
a receipt (``<environment directory>/web/provision/<app>.json``) records the resulting image ids and is
checked against the local images before every deployment.

Steps, each logged to standard error:

1. verify the recipe and the seed scripts against the package's lock file;
2. download the source archive (HTTPS only, size limit) and compare its SHA-256 with the recipe's;
3. start the two runtime containers (database; web in the database's network namespace, no outside network),
   unpack the source, run the upstream command-line installer and the package's seed scripts;
4. export the database as a logical dump and the site's files as an archive, and check both (row counts,
   content digest of the site, no statements or files that do not belong there);
5. copy both into fresh containers of the runtime images and commit them as local images.

Nothing is uploaded and no image is pulled.
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

from duplexcua.envs.web.deployment import IMAGE_PREFIX, Run, run_command
from duplexcua.envs.web.package import (IMAGE_ID, PLATFORM, TAG_PREFIX, EnvPackage, PackageError, file_sha256,
                                        local_images)

RECIPE = "recipe.json"
CONTAINER_PREFIX = "duplexcua-provision-"
LABEL = "org.duplexcua.provisioned"  # on a provisioned image: the digest of what it was built from
DOWNLOAD_TIMEOUT_S = 300
INSTALL_TIMEOUT_S = 300
DB_START_TRIES = 90
SERVE_START_TRIES = 60
HOLD_S = 1200  # how long the web container is kept alive for the installation
FORBIDDEN_SQL = re.compile(rb"(?im)^(?:GRANT|CREATE USER|CHANGE MASTER|SOURCE|INSTALL PLUGIN)\b|PRIVATE KEY-----")
DB_CLIENT = ("sh", "-ec", 'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec "$@"', "setup")
SEED_BOOTSTRAP = """
import importlib, socket, time
for _ in range({tries}):
    try:
        socket.create_connection(('127.0.0.1', {port}), 2).close()
        break
    except OSError:
        time.sleep(1)
else:
    raise RuntimeError("the web server did not start")
importlib.import_module({entry!r}).main()
"""

Log = Callable[[str], None]


class ProvisionError(PackageError):
    """An application could not be installed on this host."""


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def docker(*args: str, data: bytes | None = None, output: Any = subprocess.PIPE, timeout: float = 240,
           quiet: bool = False) -> bytes:
    """Run ``docker`` with ``args``; returns its standard output. Raises on a non-zero exit status. ``quiet``
    keeps Docker's own error text off the terminal, for a question whose "no" the caller explains itself."""
    return subprocess.run(["docker", *args], input=data, stdout=output, check=True, timeout=timeout,
                          stderr=subprocess.DEVNULL if quiet else None).stdout


def download(url: str, target: Path, max_bytes: int) -> None:
    """Fetch ``url`` over HTTPS into ``target``; at most ``max_bytes``."""
    if not url.startswith("https://"):
        raise ProvisionError("the source archive must be fetched over HTTPS")
    with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_S) as response, target.open("xb") as out:
        if not response.geturl().startswith("https://"):
            raise ProvisionError("the source archive was redirected away from HTTPS")
        size = 0
        while chunk := response.read(1 << 20):
            size += len(chunk)
            if size > max_bytes:
                raise ProvisionError("the source archive is larger than the recipe allows")
            out.write(chunk)


def unpack_source(path: Path, source: Mapping[str, Any], owner: int) -> bytes:
    """The upstream archive as a plain tar of the site's files: checksum verified, the top directory removed,
    only regular files and directories, owned by ``owner``."""
    if file_sha256(path) != source["sha256"]:
        raise ProvisionError("the downloaded source archive does not match the pinned SHA-256")
    stream, count = io.BytesIO(), 0
    with tarfile.open(path, "r:gz") as src, tarfile.open(fileobj=stream, mode="w") as out:
        for item in src:
            parts = PurePosixPath(item.name).parts
            if not parts or parts[0] != source["root"] or ".." in parts or not (item.isdir() or item.isfile()):
                raise ProvisionError("unexpected member in the source archive")
            if len(parts) == 1:
                continue
            info = tarfile.TarInfo(str(PurePosixPath(*parts[1:])))
            info.type, info.size = item.type, item.size
            info.uid = info.gid = owner
            info.mode = 0o755 if item.isdir() else 0o644
            count += item.isfile()
            out.addfile(info, src.extractfile(item) if item.isfile() else None)
    if count != source["files"]:
        raise ProvisionError("the source archive is incomplete")
    return stream.getvalue()


def single_file(name: str, data: bytes, uid: int = 0, mode: int = 0o644) -> bytes:
    """A tar archive with one file."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.uid = info.gid = uid
        info.mode, info.size = mode, len(data)
        tar.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def _temporary(stack: ExitStack, image: str, *options: str, command: tuple[str, ...] = ()) -> str:
    name = CONTAINER_PREFIX + secrets.token_hex(12)
    container = docker("create", "--pull=never", "--name", name, *options, image, *command).decode().strip()
    stack.callback(docker, "rm", "-fv", container)
    return container


def _fill(values: Any, **names: str) -> Any:
    if isinstance(values, str):
        for name, value in names.items():
            values = values.replace("{" + name + "}", value)
        return values
    if isinstance(values, Mapping):
        return {key: _fill(value, **names) for key, value in values.items()}
    return [_fill(value, **names) for value in values]


def install(recipe: Mapping[str, Any], inputs: Path, bases: Mapping[str, str], archive: Path, folder: Path,
            log: Log = _log) -> None:
    """Install and seed the application in disposable containers; write ``fixture.sql`` and ``web.tar`` to
    ``folder``."""
    site, user, database = recipe["site"], recipe["site_user"], recipe["database"]
    source = unpack_source(archive, recipe["source"], recipe["site_owner"])
    password = secrets.token_hex(20)
    with ExitStack() as stack:
        db = _temporary(stack, bases[recipe["db_image"]], "--network", "none", "-e", "TZ=UTC",
                        "-e", "MARIADB_ROOT_PASSWORD=" + password, "--entrypoint", "docker-entrypoint.sh",
                        command=tuple(recipe["db_args"]))
        docker("start", db)
        web = _temporary(stack, bases[recipe["web_image"]], "--network", "container:" + db, "-e", "TZ=UTC",
                         "--entrypoint", "python3", command=("-c", f"import time; time.sleep({HOLD_S})"))
        docker("start", web)
        docker("exec", web, "chown", f"{recipe['site_owner']}:{recipe['site_owner']}", site)
        docker("cp", "-a", "-", web + ":" + site, data=source)
        del source
        client = ["exec", db, *DB_CLIENT]
        sql = [*client, "mariadb", "-h127.0.0.1", "-uroot", "-NB"]
        for _ in range(DB_START_TRIES):
            if not subprocess.run(["docker", *sql, "-e", "SELECT 1"], capture_output=True, timeout=8).returncode:
                break
            time.sleep(1)
        else:
            raise ProvisionError("the database of the installation did not start")
        log(f"Installing {recipe['title']} in containers without network access")
        step = recipe["install"]
        command = ["exec", "-u", user, "-w", f"{site}/{step['directory']}", web,
                   *_fill(step["command"], db_password=password)]
        result = subprocess.run(["docker", *command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=INSTALL_TIMEOUT_S)
        check = f"echo (int)file_exists({step['installed_file']!r});"
        if result.returncode or docker("exec", web, "php", "-r", check) != b"1":
            message = result.stdout.decode(errors="replace").replace(password, "***")
            raise ProvisionError("the upstream installer failed: " + message[-1200:])
        docker("exec", web, "rm", "-rf", f"{site}/{step['directory']}")
        catalog = json.loads(docker("exec", "-i", "-u", user, web, "php",
                                    data=(inputs / recipe["catalog"]["script"]).read_bytes()))
        if any(len(catalog[name]) != count for name, count in recipe["catalog"]["lists"].items()):
            raise ProvisionError("the catalogue of the seed was not generated completely")
        docker("exec", "-d", web, *recipe["serve"])
        seed = recipe["seed"]
        for path, name in seed["modules"].items():
            docker("cp", "-", web + ":/tmp", data=single_file(path, (inputs / name).read_bytes()))
        environment = [f"{key}={value}" for key, value in _fill(seed["env"], db_password=password).items()]
        log("Running the package's seed scripts")
        docker("exec", "-i", "-w", "/tmp", "-u", user, *(part for item in environment for part in ("-e", item)),
               web, "python3", "-B", "-", output=sys.stderr,
               data=SEED_BOOTSTRAP.format(tries=SERVE_START_TRIES, port=recipe["serve_port"],
                                          entry=seed["entry"]).encode())
        docker("exec", web, *recipe["stop"])
        clean = recipe["clean_sql"] + "".join(f"DELETE FROM {table};" for table in recipe["clear_tables"])
        docker(*sql, database, "-e", clean)
        stats = docker(*sql, database, "-e", recipe["stats"]["sql"])
        if stats.decode().strip() != recipe["stats"]["expect"]:
            raise ProvisionError(f"the seeded data is incomplete: {stats!r}")
        with (folder / "fixture.sql").open("xb") as out:
            docker(*client, "mariadb-dump", "-uroot", "--skip-comments", "--hex-blob", "--skip-triggers",
                   "--single-transaction", "--quick", "--databases", database, output=out)
        select = recipe["web_select"]
        with (folder / "web.tar").open("xb") as out:
            docker("exec", "-i", "-u", user, web, "python3", "-B", "-", *select["arguments"],
                   data=(inputs / select["script"]).read_bytes(), output=out)


def check_fixture(recipe: Mapping[str, Any], sql: bytes) -> None:
    """Raise unless the dump holds the application's database only, has rows, leaves the cleared tables
    empty and carries no statement that grants access or loads code."""
    if re.findall(rb"(?im)^USE `(\w+)`;", sql) != [recipe["database"].encode()]:
        raise ProvisionError("the exported database is not the application's alone")
    if FORBIDDEN_SQL.search(sql):
        raise ProvisionError("the exported database contains a statement that does not belong in a fixture")
    for table in recipe["clear_tables"]:
        if f"INSERT INTO `{table}`".encode() in sql:
            raise ProvisionError(f"the exported database has rows in {table}")
    if not re.search(rb"(?m)^INSERT INTO `", sql):
        raise ProvisionError("the exported database is empty")


def site_digest(web: Path) -> str:
    """The content digest of a site archive: sha256 of ``{path below html/: sha256}`` as sorted JSON."""
    files = {}
    with tarfile.open(web, "r:") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if not (member.isfile() or member.isdir()) or not parts or parts[0] != "html" or ".." in parts:
                raise ProvisionError(f"unexpected path in the site archive: {member.name}")
            if member.isfile():
                files[member.name[5:]] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def materialize(recipe: Mapping[str, Any], bases: Mapping[str, str], folder: Path, log: Log = _log) -> dict[str, Any]:
    """Check the exported fixture and site and store them as local images on top of the runtime images.
    Returns ``{"images": {image name: id}, "seed": digest, "inputs": {...}}``."""
    web, sql = folder / "web.tar", folder / "fixture.sql"
    record = {"app": recipe["app"], "web": file_sha256(web), "sql": file_sha256(sql),
              "source": recipe["source"]["sha256"]}
    seed = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    check_fixture(recipe, sql.read_bytes())
    digest = site_digest(web)
    if digest != recipe["web_digest"]:
        raise ProvisionError(f"the installed site differs from the one the recipe expects: {digest}")
    log("Creating the local images")
    seed_file = PurePosixPath(recipe["seed_id_file"])
    result = {}
    for name in (recipe["db_image"], recipe["web_image"]):
        with ExitStack() as stack:
            # Commit only containers that never ran.
            container = _temporary(stack, bases[name], "--network", "none")
            # Unpacked at the root: the runtime images do not have the seed directory yet.
            docker("cp", "-", container + ":/", data=single_file(str(seed_file.relative_to("/")), (seed + "\n").encode()))
            if name == recipe["web_image"]:
                docker("cp", "-a", "-", f"{container}:{recipe['seed_root']}", data=web.read_bytes())
            else:
                for file_name, content in (("fixture.sql", sql.read_bytes()), ("grants.sql", recipe["grants_sql"].encode())):
                    docker("cp", "-a", "-", container + ":/docker-entrypoint-initdb.d",
                           data=single_file(file_name, content, uid=999, mode=0o400))
            image = docker("commit", "--change", f"LABEL {LABEL}={seed}", container).decode().strip()
            if not IMAGE_ID.fullmatch(image):
                raise ProvisionError("unexpected id of a created image")
            # A name keeps the image out of the reach of `docker image prune`.
            docker("image", "tag", image, f"{TAG_PREFIX}{name.lower().replace('_', '-')}:provisioned-{seed[:12]}")
            result[name] = image
    return {"images": result, "seed": seed, "inputs": record}


def validate_receipt(receipt: Any, recipe: Mapping[str, Any], bases: Mapping[str, str], identity: str) -> dict[str, str]:
    """``{image name: id}`` of a receipt whose images exist locally, were built on the package's runtime
    images and carry the receipt's seed. Raises :class:`ProvisionError` (or ``CalledProcessError`` when an
    image is gone)."""
    if not isinstance(receipt, dict) or receipt.get("package") != identity:
        raise ProvisionError("the receipt belongs to another package or recipe")
    record, images = receipt["inputs"], receipt["images"]
    if (record["source"] != recipe["source"]["sha256"] or record["app"] != recipe["app"]
            or receipt["seed"] != hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()):
        raise ProvisionError("the receipt does not match its inputs")
    names = {recipe["db_image"], recipe["web_image"]}
    if not isinstance(images, dict) or set(images) != names or \
            not all(isinstance(i, str) and IMAGE_ID.fullmatch(i) for i in images.values()):
        raise ProvisionError("the receipt names invalid images")
    for name in sorted(names):
        base, image = json.loads(docker("image", "inspect", bases[name], images[name], quiet=True))
        if (image["Id"] != images[name] or image["RootFS"]["Layers"][:-1] != base["RootFS"]["Layers"]
                or (image["Config"].get("Labels") or {}).get(LABEL) != receipt["seed"]
                or (image["Os"], image["Architecture"]) != PLATFORM):
            raise ProvisionError("a provisioned image is not the one the receipt describes")
    return dict(images)


def load_recipe(package: EnvPackage, app: str) -> tuple[dict[str, Any], Path, str]:
    """The recipe of ``app``, the directory of its inputs, and the identity a receipt is bound to. Every
    file is compared with the lock file first."""
    spec, directory = package.provision_spec(app), package.provision_dir(app)
    expected = {RECIPE: spec["recipe_sha256"], **spec["files"]}
    for name, digest in expected.items():
        path = directory / name
        if not path.is_file() or file_sha256(path) != digest:
            raise ProvisionError(f"{path} is missing or does not match the package's lock file")
    recipe = json.loads((directory / RECIPE).read_bytes())
    if recipe.get("app") != app or set(recipe["inputs"]) != set(spec["files"]):
        raise ProvisionError(f"{directory / RECIPE} does not describe {app}")
    identity = hashlib.sha256(json.dumps([package.lock_sha256, expected], sort_keys=True).encode()).hexdigest()
    return recipe, directory, identity


def base_images(package: EnvPackage, recipe: Mapping[str, Any], run: Run = run_command) -> dict[str, str]:
    """``{image name: local id}`` of the runtime images, loaded from the package archive when missing."""
    names = (recipe["db_image"], recipe["web_image"])
    pins = {name: list(package.images[IMAGE_PREFIX + name]) for name in names}

    def found() -> dict[str, str]:
        have = local_images([i for pair in pins.values() for i in pair], run)
        return {name: next(i for i in pair if i in have) for name, pair in pins.items() if have.intersection(pair)}

    bases = found()
    if len(bases) != len(pins):
        if not package.archive.is_file():
            raise ProvisionError(f"{package.archive} is missing; get the package again with: duplexcua env pull web")
        run(["docker", "image", "load", "-i", str(package.archive)])
        bases = found()
    if len(bases) != len(pins):
        raise ProvisionError("Docker does not have the runtime images of the application")
    return bases


def provision(package: EnvPackage, app: str, receipt_dir: str | Path, *, run: Run = run_command,
              log: Log = _log, fetch: Callable[[str, Path, int], None] = download) -> dict[str, str]:
    """Install ``app`` on this host unless a valid receipt says it is installed, and return ``{image
    variable: local image id}`` of its images. Raises :class:`ProvisionError`."""
    recipe, inputs, identity = load_recipe(package, app)
    bases = base_images(package, recipe, run)
    directory = Path(receipt_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{app}.json"
    with (directory / f"{app}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            try:
                images = validate_receipt(json.loads(path.read_text()), recipe, bases, identity)
                return {IMAGE_PREFIX + name: image for name, image in images.items()}
            except (subprocess.CalledProcessError, ProvisionError, ValueError, KeyError, TypeError):
                log(f"{app}: the earlier installation on this host is not usable any more; installing again")
        source = recipe["source"]
        log(f"{app} is shipped without its software: installing {recipe['title']} on this host (once)")
        log(f"Downloading the pinned source archive {source['url']} (sha256 {source['sha256']})")
        try:
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                folder = Path(tmp)
                archive = folder / "source.tar.gz"
                try:
                    fetch(source["url"], archive, source["max_bytes"])
                except OSError as exc:
                    raise ProvisionError(f"the source archive could not be downloaded from {source['url']}: {exc}. "
                                         f"This step needs network access to that address; the other "
                                         f"applications do not") from None
                install(recipe, inputs, bases, archive, folder, log)
                receipt = {**materialize(recipe, bases, folder, log), "package": identity,
                           "source_url": source["url"]}
                images = validate_receipt(receipt, recipe, bases, identity)
                temporary = folder / "receipt.json"
                temporary.write_text(json.dumps(receipt, indent=1) + "\n")
                temporary.replace(path)
        except subprocess.CalledProcessError as exc:
            raise ProvisionError(f"{app}: a Docker command of the installation failed with status "
                                 f"{exc.returncode}: docker {' '.join(map(str, exc.cmd[1:4]))} ...") from None
        except subprocess.TimeoutExpired as exc:
            raise ProvisionError(f"{app}: a step of the installation did not finish in {exc.timeout:g} s") from None
        log(f"{app}: installed; receipt {path}")
        return {IMAGE_PREFIX + name: image for name, image in images.items()}
