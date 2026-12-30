"""Downloads from the Hugging Face Hub and checksum verification of what was downloaded.

A published directory carries ``SHA256SUMS``: one line ``<sha256>  <relative path>`` per file. The Hub is
reached through the user's own account (``hf auth login`` or ``$HF_TOKEN``); nothing here stores a token.
"""
from __future__ import annotations

import hashlib
import os
import shlex
from fnmatch import fnmatchcase
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .errors import UserError

SUMS_FILE = "SHA256SUMS"
UNLISTED_OK = (SUMS_FILE, ".gitattributes")  # files a published directory holds without listing them
UNLISTED_DIRS = (".cache", ".git")
CHUNK = 1024 * 1024


def repair_command(command, record, *, directory=None, with_sources=False):
    """Recover the resolved commit even if the original revision was a moving branch."""
    args = command.split()
    if record.get("source") == "directory":
        return "Repeat the original --from command with the same local source"
    if command.endswith("web") and record.get("repo"):
        args += ["--repo", record["repo"]]
    revision = record.get("commit") or record.get("revision")
    if revision:
        args += ["--revision", revision]
    if record.get("suite") in ("web", "macos"):
        args += ["--suite", record["suite"]]
    if directory:
        args += ["--data" if command.endswith("fetch") else "--env-dir", str(directory)]
    if with_sources:
        args.append("--with-sources")
    return shlex.join(args)


class Hub(Protocol):
    """Where published directories come from."""

    def download(self, repo_id: str, revision: str, destination: Path, only: tuple[str, ...] | None = None) -> str:
        """Download revision ``revision`` of the dataset repository ``repo_id`` into ``destination`` and
        return the commit it resolved to. ``only``: patterns of the files wanted (default: all of them);
        ``*`` also matches ``/``."""


class HuggingFaceHub:
    """:class:`Hub` on ``huggingface_hub``, with the user's own credentials."""

    def download(self, repo_id: str, revision: str, destination: Path, only: tuple[str, ...] | None = None) -> str:
        try:
            import huggingface_hub
            from huggingface_hub import errors
        except ImportError:
            raise UserError("the huggingface_hub package is not installed", "Install it with: pip install "
                            "huggingface_hub") from None
        page = f"https://huggingface.co/datasets/{repo_id}"
        try:
            commit = huggingface_hub.HfApi().repo_info(repo_id, repo_type="dataset", revision=revision).sha
            huggingface_hub.snapshot_download(repo_id, repo_type="dataset", revision=commit,
                                              local_dir=str(destination),
                                              allow_patterns=list(only) if only is not None else None)
        except errors.GatedRepoError:
            raise UserError(f"{repo_id} is a gated repository and this account has no access yet",
                            f"Open {page}, accept the terms, then sign in with `hf auth login` (or set "
                            f"HF_TOKEN) and run the command again") from None
        except errors.RevisionNotFoundError:
            raise UserError(f"{repo_id} has no revision {revision!r}",
                            f"See the available revisions at {page}/tree/main") from None
        except errors.RepositoryNotFoundError:
            raise UserError(f"{repo_id} was not found, or this account may not see it",
                            f"Sign in with `hf auth login` (or set HF_TOKEN) with an account that accepted the "
                            f"terms at {page}") from None
        except (errors.HfHubHTTPError, OSError) as exc:
            if _refused(exc):
                # The Hub answered and said no. huggingface_hub reports this as a missing local file.
                raise UserError(f"Hugging Face refused the files of {repo_id} for this token (HTTP {_refused(exc)})",
                                f"Accept the terms at {page}. A fine-grained token also needs the permission "
                                f"\"Read access to contents of all public gated repos you can access\"; change it "
                                f"at https://huggingface.co/settings/tokens, or sign in with a read token "
                                f"(`hf auth login`), then run the command again") from None
            raise UserError(f"the download from {repo_id} failed: {type(exc).__name__}: {exc}",
                            "Check the network connection and run the command again; files already "
                            "downloaded are kept") from None
        return commit


def _refused(exc: BaseException | None) -> int | None:
    """401 or 403 when a request behind ``exc`` was answered with it, else None."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (401, 403):
            return status
        exc = exc.__cause__ or exc.__context__
    return None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class SumsResult:
    """Outcome of a checksum verification. ``unlisted`` files are present but not in ``SHA256SUMS``."""

    files: int = 0
    sums_sha256: str | None = None
    missing: list[str] = field(default_factory=list)
    mismatched: list[str] = field(default_factory=list)
    unlisted: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.mismatched


def read_sums(root: Path) -> dict[str, str]:
    """``{relative path: sha256}`` from ``<root>/SHA256SUMS``. Raises :class:`UserError` for a malformed
    file or a path that leaves the directory."""
    out: dict[str, str] = {}
    for number, line in enumerate((root / SUMS_FILE).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        digest, separator, name = line.partition("  ")
        name = name.lstrip("*")
        parts = Path(name).parts
        if (not separator or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                or not name or Path(name).is_absolute() or ".." in parts or name in out):
            raise UserError(f"{root / SUMS_FILE}, line {number}: not a valid checksum line")
        out[name] = digest
    return out


def verify_sums(root: str | os.PathLike[str], ignore: tuple[str, ...] = (),
                only: tuple[str, ...] | None = None) -> SumsResult:
    """Check every file listed in ``<root>/SHA256SUMS`` and report files that are not listed. ``ignore``
    names further top-level files that need not be listed. ``only``: the patterns a partial download asked for;
    listed files that match none of them are not expected and not checked."""
    root = Path(root)
    sums = read_sums(root)
    expected = {name: digest for name, digest in sums.items()
                if only is None or any(fnmatchcase(name, pattern) for pattern in only)}
    result = SumsResult(files=len(expected), sums_sha256=file_sha256(root / SUMS_FILE))
    for name, digest in expected.items():
        path = root / name
        if not path.is_file():
            result.missing.append(name)
        elif file_sha256(path) != digest:
            result.mismatched.append(name)
    for directory, folders, files in os.walk(root):
        relative = Path(directory).relative_to(root)
        if relative == Path("."):
            folders[:] = [f for f in folders if f not in UNLISTED_DIRS]
        for name in files:
            listed = (relative / name).as_posix()
            if listed not in sums and listed not in UNLISTED_OK and listed not in ignore:
                result.unlisted.append(listed)
    result.unlisted.sort()
    return result
