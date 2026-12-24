"""The plan of a run: which items, with which model, data, platform profile and environment.

``plan.json`` is written once, before the first trial, and never changed. A resumed run must produce the same
plan again; anything that differs is reported by name and the run does not start.

Task selection (``--tasks``)::

    all                    every item of the suite and language, in dataset order
    NAME                   a named subset from the dataset (tasks/<suite>/subsets.json), for example quickstart
    id1,id2,...            item ids, in the order given
    FILE                   a file with one item id per line (# starts a comment)
    type:NAME, app:NAME    filters; several may be joined with commas (same kind: either, different kinds: both)
"""
from __future__ import annotations

import dataclasses
import datetime
import difflib
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from duplexcua.api import ITEM_TYPES
from duplexcua.tasks import Dataset, DatasetError

PLAN_VERSION = 1
PLAN_FILE = "plan.json"
MAX_ATTEMPTS = 3
DATASET_RECORD = ".duplexcua-dataset.json"  # written by ``duplexcua fetch`` into the dataset directory
SUBSETS_FILE = "tasks/{suite}/subsets.json"
FILTERS = ("type", "app")
VOLATILE = ("created_utc",)  # plan fields that may differ between a run and its resumption


class PlanError(ValueError):
    """The request cannot be planned, or does not match the saved plan of the run."""


def code_identity() -> dict[str, Any]:
    """Record the actual checkout only when this package belongs to it, never the caller's cwd."""
    root = Path(__file__).resolve().parents[2]
    if (root / ".git").exists():
        def git(*args):
            return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL,
                                           timeout=5, text=True,
                                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).strip()
        try:
            git("ls-files", "--error-unmatch", "duplexcua/runner/plan.py")
            commit = git("rev-parse", "--verify", "HEAD")
            dirty = bool(git("status", "--porcelain", "--", "duplexcua", "env-images", "pyproject.toml", "uv.lock"))
            return {"source": "git", "commit": commit, "dirty": dirty}
        except (OSError, subprocess.SubprocessError):
            pass
    return {"source": "package", "commit": None, "dirty": None}


def dataset_identity(root: str | os.PathLike[str]) -> dict[str, Any]:
    """What is known about the dataset directory's origin: the record ``duplexcua fetch`` left there, reduced
    to the fields a plan stores. Every value is None for a directory that was not fetched with it."""
    path = Path(root) / DATASET_RECORD
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        record = {}
    return {name: record.get(name) for name in ("repo", "revision", "commit", "sha256sums_sha256", "verified")}


def subsets(dataset: Dataset, suite: str) -> dict[str, list[str]]:
    """The named subsets the dataset defines for a suite; empty when it defines none."""
    try:
        raw = dataset.json(SUBSETS_FILE.format(suite=suite))
    except DatasetError:
        return {}
    out = {}
    for name, value in raw.items():
        ids = value.get("item_ids") if isinstance(value, Mapping) else value
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise PlanError(f"subset {name!r} in {SUBSETS_FILE.format(suite=suite)} is not a list of item ids")
        out[name] = list(ids)
    return out


def _unknown(ids: Sequence[str], known: Sequence[str], where: str) -> PlanError:
    lines = []
    for item_id in ids[:5]:
        close = difflib.get_close_matches(item_id, known, n=1)
        lines.append(f"  {item_id}" + (f"   (did you mean {close[0]}?)" if close else ""))
    more = f"\n  ... and {len(ids) - 5} more" if len(ids) > 5 else ""
    return PlanError(f"{len(ids)} item id(s) {where} are not in the dataset:\n" + "\n".join(lines) + more
                     + "\nList the items with: duplexcua tasks list")


def select_items(dataset: Dataset, suite: str, language: str, spec: str) -> list[str]:
    """The item ids a ``--tasks`` argument selects (module docstring). Raises :class:`PlanError`."""
    cards = dataset.cards(suite, language)
    known = list(cards)
    spec = spec.strip()
    if not spec:
        raise PlanError("the task selection is empty")
    if spec == "all":
        return known
    parts = [part.strip() for part in spec.split(",") if part.strip()]
    if all(part.partition(":")[0] in FILTERS and ":" in part for part in parts):
        wanted: dict[str, set[str]] = {}
        for part in parts:
            kind, _, value = part.partition(":")
            wanted.setdefault(kind, set()).add(value)
        apps = sorted({card.app for card in cards.values()})
        for value in sorted(wanted.get("type", ())):
            if value not in ITEM_TYPES:
                raise PlanError(f"unknown item type {value!r}. Types: {', '.join(ITEM_TYPES)}")
        for value in sorted(wanted.get("app", ())):
            if value not in apps:
                raise PlanError(f"unknown application {value!r}. Applications: {', '.join(apps)}")
        ids = [i for i, card in cards.items()
               if all(getattr(card, kind) in values for kind, values in wanted.items())]
        if not ids:
            raise PlanError(f"no {suite}/{language} item matches {spec}")
        return ids
    named = subsets(dataset, suite)
    if spec in named:
        ids, where = named[spec], f"of the subset {spec!r}"
    elif os.path.isfile(spec):
        with open(spec, encoding="utf-8") as handle:
            ids = [line.split("#", 1)[0].strip() for line in handle]
        ids, where = [i for i in ids if i], f"in {spec}"
    elif len(parts) == 1 and spec not in cards and "-" not in spec:
        names = ", ".join(sorted(named)) or "none"
        raise PlanError(f"{spec!r} is not an item id, a file, or a subset of this dataset (subsets: {names}). "
                        f"Use all, a subset name, item ids, a file, or type:NAME / app:NAME")
    else:
        ids, where = parts, "given"
    if not ids:
        raise PlanError(f"the task selection {spec!r} is empty")
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise PlanError(f"item id(s) listed more than once: {', '.join(duplicates[:5])}")
    missing = [i for i in ids if i not in cards]
    if missing:
        raise _unknown(missing, known, where)
    return list(ids)


def order_by_app(item_ids: Sequence[str], app_key: Mapping[str, str]) -> list[str]:
    """The order trials run in: grouped by application, applications in order of first appearance, items
    of one application in the order given."""
    groups: dict[str, list[str]] = {}
    for item_id in item_ids:
        groups.setdefault(app_key[item_id], []).append(item_id)
    return [item_id for group in groups.values() for item_id in group]


def _plain(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(type(value).__name__)


def _record(value: Any) -> Any:
    """Keep existing plan hashes when a newly added profile option is at its original default."""
    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        return value
    return {f.name: _record(getattr(value, f.name)) for f in dataclasses.fields(value)
            if not (f.metadata.get("omit_default") and getattr(value, f.name) == f.default)}


def digest(value: Any) -> str:
    """SHA-256 of the canonical JSON of a value (dataclasses as mappings, sets sorted)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = _record(value)
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     default=_plain).encode()).hexdigest()


def build_plan(*, suite: str, language: str, voice: str, tasks: str, item_ids: Sequence[str],
               model: Mapping[str, Any], model_digest: str, adapter: str, system: str, profile: Any,
               dataset: Mapping[str, Any], environment: Mapping[str, Any],
               voice_binding: Mapping[str, Any] | None = None, item_cost_cap_usd: float | None = None,
               code_version: str | None = None) -> dict[str, Any]:
    """The plan record. ``model`` is the public view of the model profile (names of key variables, never
    keys); ``profile`` the platform profile; ``dataset`` and ``environment`` their identities.
    ``item_cost_cap_usd``: what one trial may cost, None for a session that does not know its prices."""
    if code_version is None:
        from duplexcua import __version__ as code_version
    if not item_ids or len(set(item_ids)) != len(item_ids):
        raise PlanError("a plan needs a non-empty list of distinct item ids")
    return {
        "version": PLAN_VERSION, "suite": suite, "language": language, "voice": voice, "system": system,
        "adapter": adapter, "tasks": tasks, "item_ids": list(item_ids), "max_attempts": MAX_ATTEMPTS,
        "code_version": code_version, "code": code_identity(), "dataset": dict(dataset), "model": dict(model),
        "model_config_sha256": model_digest, "platform_profile_sha256": digest(profile),
        "item_cost_cap_usd": item_cost_cap_usd,
        "environment": dict(environment), "voice_binding": dict(voice_binding) if voice_binding else None,
        "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }


def write_plan(run_dir: str | os.PathLike[str], plan: Mapping[str, Any]) -> Path:
    path = Path(run_dir) / PLAN_FILE
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(plan, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def read_plan(run_dir: str | os.PathLike[str]) -> dict[str, Any]:
    path = Path(run_dir) / PLAN_FILE
    try:
        plan = json.loads(path.read_bytes())
    except OSError:
        raise PlanError(f"{run_dir} has no {PLAN_FILE}: it is not a run directory") from None
    except ValueError:
        raise PlanError(f"{path} is not valid JSON") from None
    if not isinstance(plan, dict) or plan.get("version") != PLAN_VERSION:
        raise PlanError(f"{path}: unsupported plan version {plan.get('version') if isinstance(plan, dict) else None!r}")
    return plan


def differences(saved: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Names of the plan fields (one level into mappings) whose values differ, ignoring the volatile ones."""
    out = []
    for name in sorted((set(saved) | set(new)) - set(VOLATILE)):
        a, b = saved.get(name), new.get(name)
        if a == b:
            continue
        if isinstance(a, Mapping) and isinstance(b, Mapping):
            out += [f"{name}.{key}" for key in sorted(set(a) | set(b)) if a.get(key) != b.get(key)]
        else:
            out.append(name)
    return out


def check_resume(saved: Mapping[str, Any], new: Mapping[str, Any]) -> None:
    """Raise :class:`PlanError` unless ``new`` is the plan the run was started with."""
    changed = differences(saved, new)
    if changed:
        raise PlanError("this run was started with a different plan; it cannot be resumed with these arguments.\n"
                        f"Differing: {', '.join(changed)}\n"
                        "Use the arguments, model profile, dataset and environment of the original run, or "
                        "start a new run with another --out directory")
