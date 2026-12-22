"""Verify the macOS package path without downloading a VM or mounting a disk."""
import hashlib
import json

import pytest

from duplexcua.cli import env
from duplexcua.cli.errors import UserError
from duplexcua.cli.main import main
from duplexcua.envs.macos import image


@pytest.fixture
def archive(tmp_path, monkeypatch):
    payload = b"test archive"
    monkeypatch.setattr(image, "ARCHIVE_BYTES", len(payload))
    monkeypatch.setattr(image, "SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setenv("DUPLEXCUA_ENV_DIR", str(tmp_path / "env"))
    path = tmp_path / "test.aar"
    path.write_bytes(payload)
    return path


def test_pull_verifies_before_registering(archive, capsys):
    assert main(["env", "pull", "macos", "--from", str(archive.parent)]) == 0
    assert image.SHA256 in capsys.readouterr().out
    record = image.directory() / "package.json"
    assert json.loads(record.read_bytes())["archive"] == str(archive)
    archive.write_bytes(b"fake archive")
    with pytest.raises(UserError, match="checksum"):
        env.pull("macos", source=str(archive.parent))
    with pytest.raises(UserError, match="verification"):
        env.pull("macos", source=str(archive.parent), verify=False)


def test_hub_defaults_to_pinned_revision(archive):
    class Hub:
        def download(self, repo, revision, destination):
            assert repo == image.REPO and revision == image.REVISION
            (destination / "test.aar").write_bytes(archive.read_bytes())
            return revision

    result = env.pull("macos", hub=Hub())
    assert result["origin"]["commit"] == image.REVISION
    assert result["sha256"] == image.SHA256


def test_install_service_never_overwrites_or_follows_links(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    artifact = tmp_path / "service.pyz"
    digest = image.build_service(artifact)
    (data / "opt").symlink_to(source)
    with pytest.raises(ValueError):
        image.install_service(data, artifact, digest)
    assert not list(source.iterdir())
    (data / "opt").unlink()
    (data / "opt").mkdir()
    image.install_service(data, artifact, digest)
    target = data / "opt/duplexcua/service.pyz"
    assert target.read_bytes() == artifact.read_bytes()
    assert target.stat().st_mode & 0o222 == 0
    with pytest.raises(FileExistsError):
        image.install_service(data, artifact, digest)


def test_mount_only_data_of_current_attachment():
    attachment = "/dev/disk7\n/dev/disk7s2\n/dev/disk8s1\n"
    rows = [dict(PhysicalStores=[dict(DeviceIdentifier="disk7s2")],
                 Volumes=[dict(DeviceIdentifier="disk8s1", Roles=["Data"])])]
    assert image.data_volume(attachment, rows) == "disk8s1"
    for field, value in (("DeviceIdentifier", "disk2s1"), ("Locked", True), ("MountPoint", "/")):
        invalid = [dict(rows[0], Volumes=[{**rows[0]["Volumes"][0], field: value}])]
        with pytest.raises(ValueError):
            image.data_volume(attachment, invalid)


def test_seed_config_path_avoids_download(tmp_path, monkeypatch):
    def prepare(env_root, *, existing):
        assert existing == "config.json"
        return {"seed": "test", "service_digest": "1" * 64}

    monkeypatch.setattr(image, "prepare", prepare)
    assert main(["env", "up", "macos", "--seed-config", "config.json"]) == 0


def test_stale_service_refused_before_boot(tmp_path, monkeypatch):
    path = image.directory(tmp_path) / "deployment.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"seed": "duplexcua-seed-" + "a"*16, "service_digest": "outdated"}))
    monkeypatch.setattr(image, "build_service", lambda _: "current")
    with pytest.raises(ValueError, match="differs"):
        image.deployed(tmp_path)
