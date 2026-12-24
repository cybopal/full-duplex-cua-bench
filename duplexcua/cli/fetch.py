"""``duplexcua fetch``: put the dataset into the dataset directory, verify it and record where it came from."""
from __future__ import annotations

import datetime
import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable

from duplexcua.runner.plan import DATASET_RECORD
from duplexcua.tasks import data_root

from .errors import UserError
from .hub import SUMS_FILE, Hub, HuggingFaceHub, repair_command, verify_sums

DATASET_REPO = "cybopal/full-duplex-cua-bench"
DEFAULT_REVISION = "fd28e42171655593c72e443fb55e57e22668be69"
SUITES = ("web", "macos")
SUITE_DIRS = ("audio", "tasks", "manifests", "env")  # each has one directory per suite
SKIPPED = (".cache", ".git", DATASET_RECORD)


def check_layout(root: Path) -> list[str]:
    """The suites the dataset directory has cards for. Raises :class:`UserError` for a directory that is not
    a dataset in the layout this version reads."""
    suites = [suite for suite in SUITES if any((root / "tasks" / suite).glob("*.jsonl"))]
    if not suites:
        older = (root / "audio" / "browser").is_dir() or (root / "data" / "tasks.parquet").is_file()
        raise UserError(
            f"{root} does not hold a dataset this version of duplexcua can read (no tasks/<suite>/<language>.jsonl)",
            "This looks like an earlier dataset layout; fetch a revision published for this version."
            if older else "Check --from / --revision, or fetch into an empty directory.")
    return suites


def suite_files(suite: str) -> tuple[str, ...]:
    """The patterns of the files one suite needs, and of those that belong to the dataset as a whole."""
    return tuple(f"{directory}/{suite}/*" for directory in SUITE_DIRS) + ("results/*", "assets/*", "*.md", "LICENSE",
                                                                          SUMS_FILE)


def copy_dataset(origin: Path, destination: Path) -> None:
    """Copy the files of ``origin`` into ``destination``. Links in ``origin`` are followed. Nothing is written
    through a link in ``destination``: a linked file is replaced, a linked directory is refused."""
    if origin in destination.parents or destination in origin.parents:
        raise UserError(f"{destination} and {origin} lie inside each other",
                        "Choose another dataset directory with --data DIR.")

    def checked(directory: str, names: list[str]) -> list[str]:
        target = destination / Path(directory).relative_to(origin)
        if target != destination and target.is_symlink():
            raise UserError(f"{target} is a link to another directory; copying would change the files there",
                            f"Remove the link (rm {target}) or fetch into an empty directory with --data DIR.")
        return [name for name in names if name in SKIPPED]

    def replace(source: str, target: str) -> None:
        if os.path.islink(target):
            os.unlink(target)
        shutil.copy2(source, target)

    try:
        shutil.copytree(origin, destination, dirs_exist_ok=True, ignore=checked, copy_function=replace)
    except shutil.Error as exc:
        failed = exc.args[0]
        name, _, reason = failed[0]
        raise UserError(f"{len(failed)} file(s) could not be copied, for example {name}: {reason}",
                        "A link whose target is missing cannot be followed. Pass a complete dataset directory to "
                        "--from.") from None


def fetch(*, data: str | os.PathLike[str] | None = None, revision: str | None = None,
          source: str | os.PathLike[str] | None = None, repo: str = DATASET_REPO, allow_unverified: bool = False,
          suite: str = "all", hub: Hub | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Download (or copy from the directory ``source``) the dataset into the dataset directory, verify every
    file against ``SHA256SUMS`` and write the origin record. ``suite`` limits a download to the files of one
    suite. Returns the record."""
    destination = data_root(data)
    destination.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"version": 1, "repo": None, "revision": None, "commit": None}
    only = None if suite == "all" else suite_files(suite)
    if source is not None:
        origin = Path(source).expanduser().resolve()
        if not origin.is_dir():
            raise UserError(f"--from {source}: not a directory")
        if revision is not None:
            raise UserError("--revision selects a published revision; it cannot be combined with --from")
        if suite != "all":
            raise UserError("--suite selects what is downloaded; it cannot be combined with --from")
        if origin != destination.resolve():
            log(f"Copying {origin} to {destination}")
            copy_dataset(origin, destination.resolve())
        record.update(source="directory")
    else:
        revision = revision or (DEFAULT_REVISION if repo == DATASET_REPO else "main")
        log(f"Downloading {repo} (revision {revision}) to {destination}")
        commit = (hub or HuggingFaceHub()).download(repo, revision, destination, only)
        record.update(source="hub", repo=repo, revision=revision, commit=commit, suite=suite)
    suites = check_layout(destination)
    if (destination / SUMS_FILE).is_file():
        log("Verifying checksums")
        sums = verify_sums(destination, ignore=(DATASET_RECORD,), only=only)
        if not sums.ok:
            bad = sums.missing + sums.mismatched
            listing = "\n".join(f"  {name}" for name in bad[:10]) + (f"\n  ... and {len(bad) - 10} more"
                                                                    if len(bad) > 10 else "")
            raise UserError(f"{len(sums.missing)} file(s) missing and {len(sums.mismatched)} changed in "
                            f"{destination}:\n{listing}", "Do not use it for evaluation as it is. Repair it by running the "
                            "command again: " + repair_command("duplexcua fetch", record, directory=data))
        if sums.unlisted:
            log(f"Note: {len(sums.unlisted)} file(s) in {destination} are not part of the dataset "
                f"(for example {sums.unlisted[0]})")
            if any(name.startswith("audio/") for name in sums.unlisted):
                log("Unlisted audio remains on disk. Check withdrawal notices and remove affected recordings "
                    "and copies according to the dataset license. Fetch never deletes local files.")
        record.update(verified=True, sha256sums_sha256=sums.sums_sha256, files=sums.files)
    elif allow_unverified:
        log(f"Warning: {destination} has no {SUMS_FILE}; the dataset is recorded as unverified")
        record.update(verified=False, sha256sums_sha256=None, files=None)
    else:
        raise UserError(f"{destination} has no {SUMS_FILE}, so the files cannot be verified",
                        "A published dataset always has one. For a directory you assembled yourself, pass "
                        "--allow-unverified.")
    record.update(suites=suites,
                  fetched_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"))
    (destination / DATASET_RECORD).write_text(json.dumps(record, indent=1) + "\n")
    return record
