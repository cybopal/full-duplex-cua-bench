"""Prepare an offline Lume seed without booting or altering the source image."""
from __future__ import annotations
import platform
import sys
import secrets
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import time

DISKUTIL = "/usr/sbin/diskutil"
REPO = "cybopal/full-duplex-cua-bench-macos-lume"
REVISION = "7942d344c0bfd46fd667ffdc58b73526187eae4c"
SHA256 = "077473af5ac1130f62caf84455c6c89d3f282d7a9d55ad879b5275c7992d17a2"
ARCHIVE_BYTES = 22886677784
HOST_ALIAS = "duplexcua-guest"
FILES = ("disk.img", "nvram.bin", "config.json")
POLICY = (b"AuthenticationMethods publickey\nPasswordAuthentication no\n"
          b"KbdInteractiveAuthentication no\nPermitRootLogin no\n"
          b"AllowUsers admin\nDisableForwarding yes\n")


def run(*args, **kwargs):
    return subprocess.check_output(args, **kwargs)


def verify_archive(stream, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Expected the trusted SHA-256 digest for the whole VM")
    if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
        raise ValueError("Wrong VM checksum, refusing to extract")
    stream.seek(0)


def data_volume(attachment, containers):
    devices = {line.split()[0] for line in attachment.splitlines() if line.strip()}
    disk = attachment.split()[0]
    volumes = [v for c in containers
               if any(p["DeviceIdentifier"] == disk.removeprefix("/dev/") + "s2"
                      for p in c["PhysicalStores"])
               for v in c["Volumes"] if v["Roles"] == ["Data"]]
    if len(volumes) != 1 or volumes[0].get("Locked") or volumes[0].get("MountPoint"):
        raise ValueError("Expected one unmounted, unlocked guest Data volume")
    volume = volumes[0]["DeviceIdentifier"]
    if not re.fullmatch(r"disk\d+s\d+", volume) or "/dev/" + volume not in devices:
        raise ValueError("Data volume does not belong to this attachment")
    return volume


def unmount(volume, mount):
    # A background reader can briefly hold the volume open. Never force a
    # detach, and only retry while the device still belongs to this mount.
    for attempt in range(3):
        try:
            run(DISKUTIL, "unmount", volume, stderr=subprocess.PIPE)
            return
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(2)
            info = plistlib.loads(run(DISKUTIL, "info", "-plist", volume))
            if info.get("MountPoint") != str(mount) or not mount.is_mount():
                raise


@contextmanager
def mounted_data(image, mount):
    mount = mount.parent.resolve() / mount.name
    mount.mkdir(mode=0o700)
    attached = run(DISKUTIL, "image", "attach", "--noMount", "--nobrowse", image).decode()
    if not re.match(r"^/dev/disk\d+\s", attached):
        raise ValueError("Unexpected diskutil attachment")
    disk = attached.split()[0]
    try:
        containers = plistlib.loads(run(DISKUTIL, "apfs", "list", "-plist"))["Containers"]
        volume = data_volume(attached, containers)
        run(DISKUTIL, "mount", "nobrowse", "-mountPoint", mount, volume)
        try:
            info = plistlib.loads(run(DISKUTIL, "info", "-plist", volume))
            if (info.get("MountPoint") != str(mount) or not info.get("WritableVolume")
                    or not mount.is_mount() or mount.is_symlink()):
                raise ValueError("Cannot verify the private guest mount")
            yield mount
        finally:
            unmount(volume, mount)
    finally:
        run(DISKUTIL, "eject", disk)
        mount.rmdir()


def guest_file(root, relative):
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink() or path.stat().st_dev != root.stat().st_dev:
            raise ValueError("Unsafe guest path")
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Unexpected guest file")
    return path


def provision(root, private):
    ssh = "private/etc/ssh/"
    auth = guest_file(root, "Users/admin/.ssh/authorized_keys")
    host = guest_file(root, ssh + "ssh_host_ed25519_key")
    pub = guest_file(root, ssh + "ssh_host_ed25519_key.pub")
    if (not guest_file(root, ssh + "sshd_config").read_bytes().startswith(POLICY)
            or set(host.parent.glob("ssh_host_*key*")) != {host, pub}
            or any(p.stat().st_size for p in (auth, host, pub))
            or any(p.stat().st_mode & 0o077 for p in (auth, host))):
        raise ValueError("Unexpected guest SSH policy, keys or permissions")
    client = private / "guest_key"
    with tempfile.TemporaryDirectory(dir=private) as tmp:
        server = Path(tmp) / "host"
        for key in (client, server):
            run("/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-C", "duplexcua",
                "-f", key, "-N", "", stdin=subprocess.DEVNULL)
        # Reuse the empty guest files to preserve their original ownership.
        auth.write_bytes(b"restrict " + client.with_suffix(".pub").read_bytes())
        host.write_bytes(server.read_bytes())
        pub.write_bytes(server.with_suffix(".pub").read_bytes())
        with (private / "guest_known_hosts").open("xb") as pin:
            pin.write((HOST_ALIAS + " ").encode() + pub.read_bytes())


def inspect_disk(path, declared, file_size):
    if type(declared) is not int or declared <= 0:
        raise ValueError("invalid disk size")
    with path.open("rb") as disk:
        sparse = disk.read(4) == b"shdw"
    if not sparse:
        if declared != file_size:
            raise ValueError("unexpected raw disk size")
        return {}

    # ASIF can compact on shutdown. Lume's diskSize may still describe
    # the original backing file. Query virtual capacity without mounting.
    try:
        raw = subprocess.check_output(
            ["/usr/sbin/diskutil", "image", "info", "--plist", str(path.resolve())],
            stderr=subprocess.PIPE, timeout=30)
        info = plistlib.loads(raw)
        capacity = info["Size Info"]["Total Bytes"]
        if (info["Image Format"] != "ASIF" or type(capacity) is not int
                or capacity < declared):
            raise ValueError("unexpected sparse image format or capacity")
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException,
            KeyError, TypeError) as exc:
        raise ValueError("cannot verify sparse disk with macOS diskutil") from exc
    return {"format": "ASIF", "virtual_bytes": capacity, "declared_bytes": declared}


def directory(env_root=None):
    root = env_root or os.environ.get("DUPLEXCUA_ENV_DIR") or "~/.cache/duplexcua/env"
    return Path(root).expanduser().resolve() / "macos"


def _publish(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(json.dumps(data, indent=2).encode())
    os.replace(handle.name, path)


def register(root: Path, origin, env_root=None):
    candidates = list(root.glob("*.aar"))
    if len(candidates) != 1:
        raise ValueError("expected one macOS Apple Archive (.aar)")
    archive, = candidates
    if archive.is_symlink() or not archive.is_file() or archive.stat().st_size != ARCHIVE_BYTES:
        raise ValueError("unexpected macOS archive type or size")
    with archive.open("rb") as stream:
        verify_archive(stream, SHA256)
    descriptor = dict(root=str(root), archive=str(archive), sha256=SHA256, origin=origin)
    _publish(directory(env_root) / "package.json", descriptor)
    return descriptor


def build_service(target):
    source = Path(__file__).resolve().parents[3] / "env-images/macos"
    if not (source / "build.py").is_file():
        source = Path(sys.prefix) / "share/duplexcua/macos"
    if not (source / "build.py").is_file():
        raise ValueError("guest service sources missing from installation")
    digest = run(sys.executable, "-I", "-B", source / "build.py", target, Path(__file__).resolve().parent)
    return digest.decode().strip()


def install_service(root, artifact, digest, *, previous=None):
    """Write only to the verified data volume of a private offline copy."""
    opt = root / "opt"
    if opt.is_symlink() or not opt.is_dir() or opt.stat().st_dev != root.stat().st_dev:
        raise ValueError("unexpected guest application directory")
    target = opt / "duplexcua"
    path = target / "service.pyz"
    content = artifact.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("service artifact verification failed")
    if previous is None:
        target.mkdir(mode=0o755)
        with path.open("xb") as output:
            output.write(content)
        target.chmod(0o755)
        path.chmod(0o444)
    else:
        # Only a private, stopped clone can be upgraded. Require the exact prior
        # service recorded by env up, never an arbitrary existing directory.
        old = guest_file(root, "opt/duplexcua/service.pyz")
        if (set(target.iterdir()) != {old} or old.stat().st_mode & 0o222
                or hashlib.sha256(old.read_bytes()).hexdigest() != previous):
            raise ValueError("unrecognized service on the cloned seed")
        with tempfile.NamedTemporaryFile(dir=target, delete=False) as output:
            output.write(content)
            os.fchmod(output.fileno(), 0o444)
        os.replace(output.name, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("service installation verification failed")


def check_seed(folder):
    if folder.is_symlink() or {p.name for p in folder.iterdir()} != set(FILES):
        raise ValueError("unexpected VM files")
    for name in FILES:
        if not guest_file(folder, name).stat().st_size:
            raise ValueError("empty VM file")
    cfg = json.loads((folder / "config.json").read_bytes())
    if cfg["os"] != "macOS" or cfg["networkMode"] != "nat" or cfg["display"] != "2662x1664":
        raise ValueError("unexpected guest configuration")
    disk = folder / "disk.img"
    if inspect_disk(disk, cfg["diskSize"], disk.stat().st_size).get("format") != "ASIF":
        raise ValueError("expected an ASIF disk")
    return cfg


def check_host(home):
    major = platform.mac_ver()[0].split(".")[0]
    if platform.system() != "Darwin" or platform.machine() != "arm64" or not major.isdigit() or int(major) < 26:
        raise ValueError("the macOS environment needs an Apple silicon Mac running macOS 26 or later")
    if run("lume", "--version").strip() != b"0.9.0":
        raise ValueError("expected Lume 0.9.0")
    volume = home.resolve()
    while not volume.is_mount():
        volume = volume.parent
    if plistlib.loads(run(DISKUTIL, "info", "-plist", volume)).get("FilesystemType") != "apfs":
        raise ValueError("Lume storage must use APFS")


def check_import_space(home):
    if shutil.disk_usage(home).free < 80 * 1024**3:
        raise ValueError("keep at least 80 GiB free for import")


def _extract(archive, seed):
    seed.mkdir(mode=0o700)
    with archive.open("rb") as stream:
        verify_archive(stream, SHA256)
        run("/usr/bin/aa", "extract", "-d", seed, "-include-type", "f",
            "-include-regex", r"^(disk\.img|nvram\.bin|config\.json)$",
            "-exclude-field", "attr,xat,acl", stdin=stream)
    for name in FILES:
        guest_file(seed, name).chmod(0o600)


def _remove_resize_guard(staging, name):
    # Lume 0.9.0 leaves a zero-byte lock beside a cloned disk after "set".
    filename = f".{name}.resize.guard"
    marker = staging / filename
    if marker.exists() or marker.is_symlink():
        if guest_file(staging, filename).stat().st_size:
            raise ValueError("unexpected Lume resize guard")
        marker.unlink()


def prepare(env_root=None, *, existing=None):
    """An existing cold seed can replace extraction. Its private keys remain in place."""
    from .provider import LumeProvider

    base = directory(env_root)
    home = Path.home().resolve()
    storage = home / ".lume"
    if not existing and not (base / "package.json").exists():
        raise ValueError("run duplexcua env pull macos first, or supply --seed-config")
    if storage.is_symlink():
        raise ValueError("expected local Lume storage")
    storage.mkdir(mode=0o700, exist_ok=True)
    check_host(storage)
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        artifact = Path(tmp) / "service.pyz"
        digest = build_service(artifact)
        source = json.loads(Path(existing).expanduser().read_bytes()) if existing else None
        origin = {"seed": source["seed"]} if source is not None else {"archive": SHA256}
        record = base / "deployment.json"
        if record.exists():
            prior = json.loads(record.read_bytes())
            if (prior["origin"] == origin and prior["service_digest"] == digest
                    and re.fullmatch(r"duplexcua-seed-[a-f0-9]{16}", prior["seed"])
                    and (storage / prior["seed"]).is_dir()):
                check_seed(storage / prior["seed"])
                return prior
        if source is None:
            check_import_space(storage)
        name = "duplexcua-seed-" + secrets.token_hex(8)
        private = home / ".duplexcua-lume" / name
        private.mkdir(mode=0o700, parents=True)
        staging = private / "staging"
        staging.mkdir(mode=0o700)
        seed = staging / name
        # Never recursively clean staging on error. A volume may still be mounted there.
        if source:
            identity = Path(source["identity"]).expanduser().resolve(strict=True)
            pins = Path(source["known_hosts"]).expanduser().resolve(strict=True)
            alias = source["host_alias"]
            provider = LumeProvider(seed=source["seed"], identity=identity, known_hosts=pins, host_alias=alias)
            info = provider._info(provider.seed)
            if info["status"] != "stopped" or info.get("savedState"):
                raise ValueError("expected a cold stopped seed")
            run("lume", "clone", provider.seed, name, "--source-storage", storage, "--dest-storage", staging)
            for file in FILES:
                if (seed / file).samefile(storage / provider.seed / file):
                    raise ValueError("clone shares a source file")
            run("lume", "set", name, "--storage", staging, "--machine-identifier", info["machineIdentifier"])
        else:
            archive = Path(json.loads((base / "package.json").read_bytes())["archive"])
            _extract(archive, seed)
            identity, pins, alias = private / "guest_key", private / "guest_known_hosts", HOST_ALIAS
        original = check_seed(seed)
        with mounted_data(seed / "disk.img", staging / "volume") as root:
            if not source:
                provision(root, private)
            install_service(root, artifact, digest, previous=source.get("service_digest") if source else None)
        if not source:
            run("lume", "set", name, "--storage", staging, "--machine-identifier", "random", "--mac-address", "random")
            cfg = check_seed(seed)
            if any(cfg[k] == original[k] for k in ("machineIdentifier", "macAddress")):
                raise ValueError("Lume did not generate new identities")
        _remove_resize_guard(staging, name)
        final = storage / name
        final.mkdir(mode=0o700)
        for filename in FILES:
            (seed / filename).rename(final / filename)
        seed.rmdir()
        staging.rmdir()
        result = dict(seed=name, identity=str(identity), known_hosts=str(pins), host_alias=alias,
                      service_digest=digest, origin=origin)
        _publish(record, result)
        return result


def verified_deployment(env_root=None):
    """Verify the selected seed is stopped and built for the current service code."""
    from .provider import LumeProvider

    path = directory(env_root) / "deployment.json"
    if not path.is_file():
        raise ValueError("no macOS deployment")
    config = json.loads(path.read_bytes())
    if not re.fullmatch(r"duplexcua-seed-[a-f0-9]{16}", config["seed"]):
        raise ValueError("unrecognized deployment")
    with tempfile.TemporaryDirectory() as tmp:
        digest = build_service(Path(tmp) / "service.pyz")
    if config["service_digest"] != digest:
        raise ValueError("installed guest service differs from this checkout")
    provider = LumeProvider(seed=config["seed"], identity=Path(config["identity"]),
                            known_hosts=Path(config["known_hosts"]), host_alias=config["host_alias"])
    if not provider.identity.is_file() or not provider.known_hosts.is_file():
        raise ValueError("missing SSH identity or guest host-key pin")
    info = provider._info(provider.seed)
    if info["status"] != "stopped" or info.get("savedState"):
        raise ValueError("expected a cold stopped seed")
    check_seed(provider.storage / provider.seed)
    return provider, config


def deployed(env_root=None):
    provider, config = verified_deployment(env_root)
    return provider, config["service_digest"]
