"""Installing an application that is shipped without its software: checks on every input and output, and the receipt
that makes it happen once. ``docker`` is scripted; the application is invented."""
import hashlib
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from duplexcua.envs.web import provision as V

BASE = {"NOTES_DB": "sha256:" + "1" * 64, "NOTES": "sha256:" + "2" * 64}
SITE = {"index.php": b"<?php", "css/a.css": b"a{}"}
SQL = b"CREATE DATABASE `notes`;\nUSE `notes`;\nINSERT INTO `page` VALUES (1);\n"
DIGEST = hashlib.sha256(json.dumps({k: hashlib.sha256(v).hexdigest() for k, v in SITE.items()},
                                   sort_keys=True).encode()).hexdigest()


def archive(files, top="", kind=tarfile.REGTYPE, mode="w"):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode=mode) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(top + name)
            info.type, info.size = kind, len(data) if kind == tarfile.REGTYPE else 0
            tar.addfile(info, io.BytesIO(data))
    return stream.getvalue()


RECIPE = {"app": "notes", "title": "Notes 1.0", "web_image": "NOTES", "db_image": "NOTES_DB", "database": "notes",
          "source": {"url": "https://example.test/notes.tar.gz", "sha256": "", "root": "notes-1", "files": 2, "max_bytes": 9},
          "clear_tables": ["log"], "web_digest": DIGEST, "seed_root": "/opt/seed", "seed_id_file": "/opt/seed/ID",
          "grants_sql": "GRANT x;", "inputs": {"seed.py": "x"}}


class Docker:
    """Containers and images as far as committing and inspecting needs them."""

    def __init__(self):
        self.images = {i: {"Id": i, "Os": "linux", "Architecture": "amd64", "RootFS": {"Layers": [i[-3:]]},
                           "Config": {}} for i in BASE.values()}
        self.containers, self.copied, self.tags = {}, [], []
        self.loud_questions = []  # inspections that would print Docker's own error for a missing image

    def __call__(self, *args, data=None, output=None, timeout=None, quiet=False):
        if args[0] == "create":
            name = f"c{len(self.containers)}"
            self.containers[name] = args[args.index("none") + 1]
            return name.encode()
        if args[0] == "cp":
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                self.copied.append((args[-1].split(":", 1)[1], sorted(tar.getnames())))
        if args[0] == "commit":
            base = self.images[self.containers[args[-1]]]
            image = "sha256:" + hashlib.sha256(args[-1].encode()).hexdigest()
            key, value = args[2].removeprefix("LABEL ").split("=")
            self.images[image] = {**base, "Id": image, "RootFS": {"Layers": base["RootFS"]["Layers"] + ["new"]},
                                  "Config": {"Labels": {key: value}}}
            return image.encode()
        if args[:2] == ("image", "tag"):
            self.tags.append(args[3])
        if args[:2] == ("image", "inspect"):
            if not quiet:
                self.loud_questions.append(args)
            return json.dumps([self.images[i] for i in args[2:]]).encode()
        return b""


@pytest.fixture
def docker(monkeypatch):
    fake = Docker()
    monkeypatch.setattr(V, "docker", fake)
    return fake


def fixture(folder: Path, sql=SQL, site=SITE):
    folder.mkdir(exist_ok=True)
    (folder / "fixture.sql").write_bytes(sql)
    (folder / "web.tar").write_bytes(archive(site, "html/"))
    return folder


def test_the_source_must_be_the_pinned_archive_of_plain_files(tmp_path):
    path = tmp_path / "source.tar.gz"

    def unpack(data, **changes):
        path.write_bytes(data)
        return V.unpack_source(path, {**RECIPE["source"], "sha256": hashlib.sha256(data).hexdigest(), **changes}, 1000)

    with tarfile.open(fileobj=io.BytesIO(unpack(archive(SITE, "notes-1/", mode="w:gz")))) as tar:
        assert sorted(tar.getnames()) == sorted(SITE) and {m.uid for m in tar} == {1000}
    with pytest.raises(V.ProvisionError, match="does not match the pinned SHA-256"):
        unpack(archive(SITE, "notes-1/", mode="w:gz"), sha256="0" * 64)
    with pytest.raises(V.ProvisionError, match="incomplete"):
        unpack(archive(SITE, "notes-1/", mode="w:gz"), files=3)
    for bad in (archive(SITE, "other/", mode="w:gz"), archive({"../x": b""}, "notes-1/", mode="w:gz"),
                archive({"link": b""}, "notes-1/", tarfile.SYMTYPE, "w:gz")):
        with pytest.raises(V.ProvisionError, match="unexpected member"):
            unpack(bad)
    with pytest.raises(V.ProvisionError, match="over HTTPS"):
        V.download("http://example.test/x", tmp_path / "x", 1)


@pytest.mark.parametrize("sql, message", [
    (SQL.replace(b"`notes`;\nINSERT", b"`other`;\nINSERT"), "not the application's alone"),
    (SQL + b"GRANT ALL ON *.* TO 'x';\n", "does not belong in a fixture"),
    (SQL + b"INSERT INTO `log` VALUES (1);\n", "has rows in log"),
    (b"USE `notes`;\n", "is empty"),
])
def test_an_export_with_foreign_content_is_refused(tmp_path, docker, sql, message):
    with pytest.raises(V.ProvisionError, match=message):
        V.materialize(RECIPE, BASE, fixture(tmp_path / "f", sql=sql), log=lambda line: None)
    assert docker.containers == {}


def test_the_installed_site_must_be_the_expected_one(tmp_path, docker):
    with pytest.raises(V.ProvisionError, match="differs from the one the recipe expects"):
        V.materialize(RECIPE, BASE, fixture(tmp_path / "f", site={**SITE, "extra.php": b""}), log=lambda line: None)


def test_images_are_committed_once_and_the_receipt_is_checked(tmp_path, docker, monkeypatch):
    package = tmp_path / "package/provision/notes"
    package.mkdir(parents=True)
    (package / "seed.py").write_text("x")
    (package / "recipe.json").write_text(json.dumps(RECIPE))
    spec = {"recipe_sha256": V.file_sha256(package / "recipe.json"), "files": {"seed.py": V.file_sha256(package / "seed.py")}}
    opened = SimpleNamespace(provision_spec=lambda app: spec, provision_dir=lambda app: package, lock_sha256="ab",
                             archive=tmp_path / "none", images={"DUPLEXCUA_IMAGE_" + n: [i, i] for n, i in BASE.items()})
    installs = []
    monkeypatch.setattr(V, "install", lambda recipe, inputs, bases, source, folder, log: (
        installs.append(bases), fixture(folder)))

    def provision():
        return V.provision(opened, "notes", tmp_path / "receipts", log=lambda line: None, fetch=lambda *a: None,
                           run=lambda args, **k: "\n".join(docker.images) if args[2] == "ls" else
                           json.dumps([docker.images[i] for i in args[3:]]))

    images = provision()
    assert set(images) == {"DUPLEXCUA_IMAGE_NOTES", "DUPLEXCUA_IMAGE_NOTES_DB"} and installs == [BASE]
    # the seed directory does not exist in the runtime images: its identifier is unpacked at the root
    assert docker.copied == [("/", ["opt/seed/ID"]), ("/docker-entrypoint-initdb.d", ["fixture.sql"]),
                             ("/docker-entrypoint-initdb.d", ["grants.sql"]), ("/", ["opt/seed/ID"]),
                             ("/opt/seed", ["html/css/a.css", "html/index.php"])]
    assert all(":provisioned-" in tag for tag in docker.tags)
    assert provision() == images and len(installs) == 1
    # checking the earlier installation never shows Docker's "No such image": provision() explains a miss itself
    assert not docker.loud_questions
    docker.images[images["DUPLEXCUA_IMAGE_NOTES"]]["Config"] = {"Labels": {}}  # another image under this id
    provision()
    assert len(installs) == 2
    (package / "seed.py").write_text("changed")
    with pytest.raises(V.ProvisionError, match="does not match the package's lock file"):
        provision()
