"""``duplexcua fetch``: a local directory source and a stand-in hub, checksum verification, the origin record."""
import hashlib
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from duplexcua.cli import fetch as F
from duplexcua.cli import hub as H
from duplexcua.cli.errors import UserError
from duplexcua.cli.main import main
from duplexcua.runner.plan import DATASET_RECORD, dataset_identity
from tests.cli.helpers import card, write_dataset


def write_sums(root: Path) -> str:
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}"
             for p in sorted(root.rglob("*")) if p.is_file() and p.name != "SHA256SUMS"]
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return hashlib.sha256((root / "SHA256SUMS").read_bytes()).hexdigest()


@pytest.fixture
def published(tmp_path):
    root = write_dataset(tmp_path / "published", [card("demo-01-control")])
    return root, write_sums(root)


class Hub:
    """Serves one directory as the repository; remembers what was asked."""

    def __init__(self, root: Path, commit: str = "0123abcd"):
        self.root, self.commit, self.asked = root, commit, None

    def download(self, repo_id, revision, destination, only=None):
        self.asked = (repo_id, revision)
        for path in self.root.rglob("*"):
            name = path.relative_to(self.root).as_posix()
            if path.is_file() and (only is None or any(fnmatchcase(name, pattern) for pattern in only)):
                target = destination / path.relative_to(self.root)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(path.read_bytes())
        (destination / ".cache").mkdir(exist_ok=True)
        (destination / ".cache" / "download.lock").write_text("")
        return self.commit


def test_fetch_from_the_hub_verifies_and_records_the_revision(published, tmp_path):
    root, sums = published
    hub, lines = Hub(root), []
    record = F.fetch(data=tmp_path / "data", revision="v1.0", hub=hub, log=lines.append)
    assert hub.asked == (F.DATASET_REPO, "v1.0")
    assert record["verified"] is True and record["commit"] == "0123abcd" and record["suites"] == ["web"]
    assert record["files"] == len((root / "SHA256SUMS").read_text().splitlines())
    assert dataset_identity(tmp_path / "data") == {"repo": F.DATASET_REPO, "revision": "v1.0", "commit": "0123abcd",
                                                   "sha256sums_sha256": sums, "verified": True}
    assert not any("not part of the dataset" in line for line in lines)  # the hub's cache and our record are fine
    # fetching again into the same directory verifies again and keeps working
    assert F.fetch(data=tmp_path / "data", hub=hub, log=lines.append)["revision"] == F.DEFAULT_REVISION
    assert len(F.DEFAULT_REVISION) == 40
    assert F.fetch(data=tmp_path / "data", revision="main", hub=hub)["revision"] == "main"


def test_fetch_from_a_directory(published, tmp_path, capsys, monkeypatch):
    root, sums = published
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path / "data"))
    assert main(["fetch", "--from", str(root)]) == 0
    assert "files verified" in capsys.readouterr().out
    identity = dataset_identity(tmp_path / "data")
    assert identity["verified"] is True and identity["revision"] is None and identity["sha256sums_sha256"] == sums
    assert (tmp_path / "data/tasks/web/en.jsonl").read_bytes() == (root / "tasks/web/en.jsonl").read_bytes()
    assert main(["fetch", "--from", str(root), "--revision", "v1"]) == 2
    assert main(["fetch", "--from", str(tmp_path / "absent")]) == 2


def test_one_suite_can_be_fetched_alone(published, tmp_path):
    root, _ = published
    for name in ("audio/macos/human/v/a.wav", "tasks/macos/en.jsonl", "results/metrics.csv"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")
    sums = write_sums(root)
    record = F.fetch(data=tmp_path / "data", suite="web", hub=Hub(root), log=lambda line: None)
    assert record["verified"] and record["suites"] == ["web"] and record["sha256sums_sha256"] == sums
    assert not (tmp_path / "data/audio/macos").exists() and (tmp_path / "data/results/metrics.csv").is_file()
    assert list((tmp_path / "data/audio/web").rglob("*.wav"))
    with pytest.raises(UserError, match="cannot be combined with --from"):
        F.fetch(data=tmp_path / "other", suite="web", source=root)


def test_links_in_a_local_source_and_in_the_dataset_directory(published, tmp_path):
    root, _ = published
    elsewhere = tmp_path / "elsewhere"
    (root / "audio/web").rename(elsewhere)
    (root / "audio/web").symlink_to(elsewhere)  # a linked directory in the source is followed
    data = tmp_path / "data"
    assert F.fetch(data=data, source=root, log=lambda line: None)["verified"]
    assert not (data / "audio/web").is_symlink()
    # a file of the dataset directory that links back to the source is replaced, not written through
    copied = data / "tasks/web/en.jsonl"
    copied.unlink()
    copied.symlink_to(root / "tasks/web/en.jsonl")
    assert F.fetch(data=data, source=root, log=lambda line: None)["verified"]
    assert not copied.is_symlink() and copied.read_bytes() == (root / "tasks/web/en.jsonl").read_bytes()
    # a linked directory there belongs to somebody else
    import shutil

    shutil.rmtree(data / "audio/web")
    (data / "audio/web").symlink_to(elsewhere)
    with pytest.raises(UserError, match="is a link to another directory"):
        F.fetch(data=data, source=root, log=lambda line: None)
    (root / "tasks/web/gone.json").symlink_to(tmp_path / "nothing")
    with pytest.raises(UserError, match="1 file\\(s\\) could not be copied(.|\n)*target is missing"):
        F.fetch(data=tmp_path / "fresh", source=root, log=lambda line: None)
    with pytest.raises(UserError, match="inside each other"):
        F.fetch(data=root / "sub", source=root, log=lambda line: None)


def test_changed_missing_and_extra_files(published, tmp_path):
    root, _ = published
    cards = root / "tasks/web/en.jsonl"
    cards.write_text(cards.read_text() + "\n")
    (root / "tasks/web/scoring/items.json").unlink()
    (root / "notes.txt").write_text("mine")
    result = H.verify_sums(root)
    assert not result.ok and result.mismatched == ["tasks/web/en.jsonl"]
    assert result.missing == ["tasks/web/scoring/items.json"] and result.unlisted == ["notes.txt"]
    with pytest.raises(UserError, match="1 file\\(s\\) missing and 1 changed") as error:
        F.fetch(data=tmp_path / "data", hub=Hub(root), log=lambda line: None)
    assert "--revision 0123abcd" in str(error.value)
    assert "tasks/web/en.jsonl" in str(error.value) and "Do not use it for evaluation" in str(error.value)
    assert not (tmp_path / "data" / DATASET_RECORD).exists()


def test_directories_that_are_not_a_dataset(published, tmp_path):
    root, _ = published
    (root / "SHA256SUMS").unlink()
    with pytest.raises(UserError, match="has no SHA256SUMS"):
        F.fetch(data=tmp_path / "a", source=root, log=lambda line: None)
    record = F.fetch(data=tmp_path / "b", source=root, allow_unverified=True, log=lambda line: None)
    assert record["verified"] is False and dataset_identity(tmp_path / "b")["verified"] is False
    older = tmp_path / "older"
    (older / "audio/browser/human").mkdir(parents=True)
    with pytest.raises(UserError, match="earlier dataset layout"):
        F.fetch(data=tmp_path / "c", source=older, log=lambda line: None)


@pytest.mark.parametrize("line", ["abc  file", "0" * 64 + " file", "0" * 64 + "  ../escape", "0" * 64 + "  /abs"])
def test_malformed_checksum_lines(tmp_path, line):
    (tmp_path / "SHA256SUMS").write_text(line + "\n")
    with pytest.raises(UserError, match="not a valid checksum line"):
        H.read_sums(tmp_path)


def test_hub_errors_say_what_to_do(tmp_path, monkeypatch):
    import huggingface_hub
    from huggingface_hub import errors

    class Response:
        status_code, headers, request = 403, {}, None

    def refuse(self, repo_id, **options):
        raise errors.GatedRepoError("gated", response=Response())

    monkeypatch.setattr(huggingface_hub.HfApi, "repo_info", refuse)
    with pytest.raises(UserError, match="gated repository") as error:
        H.HuggingFaceHub().download("org/name", "main", tmp_path)
    assert "accept the terms" in str(error.value) and "hf auth login" in str(error.value)

    # a fine-grained token without the gated-repository permission: the files are refused, not unreachable
    class Info:
        sha = "0123abcd"

    def refuse_files(repo_id, **options):
        try:
            raise errors.HfHubHTTPError("403 Forbidden", response=Response())
        except errors.HfHubHTTPError as cause:
            raise errors.LocalEntryNotFoundError("cannot find the requested files in the local cache") from cause

    monkeypatch.setattr(huggingface_hub.HfApi, "repo_info", lambda self, repo_id, **options: Info())
    monkeypatch.setattr(huggingface_hub, "snapshot_download", refuse_files)
    with pytest.raises(UserError, match="refused the files .*HTTP 403") as error:
        H.HuggingFaceHub().download("org/name", "main", tmp_path)
    assert "public gated repos" in str(error.value) and "network" not in str(error.value)

    def offline(repo_id, **options):
        raise errors.LocalEntryNotFoundError("cannot find the requested files in the local cache")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", offline)
    with pytest.raises(UserError, match="Check the network connection"):
        H.HuggingFaceHub().download("org/name", "main", tmp_path)


def test_repair_preserves_requested_suite_and_resolved_revision(published, tmp_path):
    from duplexcua.cli.doctor import dataset_checks

    root, _ = published
    destination = tmp_path / "my data"
    F.fetch(data=destination, revision="main", suite="web", hub=Hub(root))
    (destination / "SHA256SUMS").write_text("broken")
    check, = dataset_checks("web", str(destination))
    assert "--revision 0123abcd --suite web" in str(check)
    assert str(destination) in str(check)


def test_unlisted_recording_warns_without_removing_local_files(published, tmp_path):
    root, _ = published
    directory = tmp_path / "local"
    old = directory / "audio" / "web" / "retired.wav"
    old.parent.mkdir(parents=True)
    old.touch()
    lines = []
    F.fetch(data=directory, hub=Hub(root), log=lines.append)
    assert old.exists() and "withdrawal" in " ".join(lines)
