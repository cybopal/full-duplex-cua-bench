"""The package build: what the derived images' configuration keeps, and the archive with cleaned configurations."""
import importlib.util
import io
import json
import tarfile
from hashlib import sha256
from pathlib import Path

from duplexcua.envs.web.package import archive_ids

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("env_images_web_build", REPO / "env-images/web/build.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

CONFIG = {"os": "linux", "architecture": "amd64", "rootfs": {"type": "layers", "diff_ids": ["sha256:1"]},
          "config": {"Env": ["PATH=/bin", "FDCUA_SEED_DIRS=data=/data", "FDBENCH_VAD_PYLIB=/opt/x", "FDBENCH_TODAY=2027-06-15",
                             "DUPLEXCUA_SERVICE_SEED_DIRS=data=/data"],
                     "Labels": {"org.fdcua.internal.audit": "x", "maintainer": "upstream", "org.duplexcua.env-api": "1"},
                     "Entrypoint": ["python3", "service.py"], "User": "7"},
          "history": [{"created_by": "RUN make"}, {"comment": "Internal derivative for review; filtered", "empty_layer": True}]}


def write(path, documents, blobs):
    with tarfile.open(path, "w") as tar:
        for name, data in {**{k: json.dumps(v).encode() for k, v in documents.items()}, **blobs}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_only_leftovers_of_earlier_builds_are_removed():
    clean = B.clean_config(CONFIG)
    assert clean["config"] == {**CONFIG["config"],
                               "Env": ["PATH=/bin", "FDBENCH_TODAY=2027-06-15", "DUPLEXCUA_SERVICE_SEED_DIRS=data=/data"],
                               "Labels": {"maintainer": "upstream", "org.duplexcua.env-api": "1"}}
    assert clean["rootfs"] == CONFIG["rootfs"] and clean["history"] == [
        {"created_by": "RUN make"}, {"comment": B.REMARK_NOW, "empty_layer": True}]


def test_the_cleaned_archive_is_valid_and_keeps_the_layers(tmp_path):
    layer, config = b"layer bytes", json.dumps(CONFIG).encode()
    digest = {name: "sha256:" + sha256(data).hexdigest() for name, data in (("layer", layer), ("config", config))}
    manifest = json.dumps({"mediaType": B.OCI_MANIFEST, "config": {"digest": digest["config"], "size": len(config)},
                           "layers": [{"digest": digest["layer"], "size": len(layer)}]}).encode()
    digest["manifest"] = "sha256:" + sha256(manifest).hexdigest()
    blobs = {"blobs/sha256/" + digest[n][7:]: d for n, d in (("layer", layer), ("config", config), ("manifest", manifest))}
    write(tmp_path / "raw.tar", {
        "index.json": {"schemaVersion": 2, "manifests": [{"digest": digest["manifest"], "mediaType": B.OCI_MANIFEST}]},
        "manifest.json": [{"Config": "blobs/sha256/" + digest["config"][7:], "RepoTags": None}]}, blobs)
    renamed = B.clean_archive(tmp_path / "raw.tar", tmp_path / "images.tar")
    pairs = archive_ids(tmp_path / "images.tar")  # the reader of the package: digests, platform and inventories
    assert renamed == {digest["manifest"]: next(iter(pairs))} and pairs == B.archive_pairs(tmp_path / "images.tar")
    with tarfile.open(tmp_path / "images.tar") as tar:
        names = tar.getnames()
        assert len(names) == len(set(names)) == 5 and "blobs/sha256/" + digest["config"][7:] not in names
        assert tar.extractfile("blobs/sha256/" + digest["layer"][7:]).read() == layer
        stored = json.load(tar.extractfile("blobs/sha256/" + next(iter(pairs.values()))[7:]))
    assert stored == B.clean_config(CONFIG)


def test_every_configured_image_belongs_to_an_application_and_its_hook_exists():
    table = json.loads((REPO / "env-images/web/images.json").read_text())
    known = set().union(*(B.compose_images(path.parent.name) for path in (REPO / "env-images/web/compose").glob("*/*.yml")))
    assert set(table["images"]) <= known
    for name, spec in table["images"].items():
        if spec.get("hook"):
            assert (REPO / "env-images/web/service/hooks" / (spec["hook"] + ".py")).is_file(), name


def test_the_interface_version_is_the_same_everywhere():
    from duplexcua.envs.web.provider import SUPPORTED_ENV_API

    base = REPO / "env-images/web"
    assert B.ENV_API in SUPPORTED_ENV_API
    for path, text in (("service/service.py", 'ENV_API = "{}"'), ("browser/serve.py", 'ENV_API = "{}"'),
                       ("service/hooks/firefly_web.php", "const ENV_API = '{}';")):
        assert text.format(B.ENV_API) in (base / path).read_text(), path


def test_the_package_carries_the_licence_notices(tmp_path):
    assert B.copy_notices(tmp_path) == ["THIRD_PARTY_NOTICES.md", "third_party"]
    carried = {p.relative_to(tmp_path).as_posix() for p in (tmp_path / "third_party").rglob("*") if p.is_file()}
    assert {"third_party/go/NOTICES.txt", "third_party/mail/packages.csv", "third_party/nextcloud/COPYING"} <= carried
    assert not [name for name in carried if name.endswith(".py")]
