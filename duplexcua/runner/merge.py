"""Combine runs of one system under one set of conditions into one run directory.

Several runs with disjoint items, for example one per application, are one evaluation done in parts. The merged
directory is an ordinary run directory: its plan lists the items of all parts, its ``trials/`` holds their trials
(hard links, or copies on another file system), its ledger is theirs one after the other. ``score`` and ``report``
treat it like any other run.

Merging is a step of its own rather than an option of ``score``, so that the combination is on disk with its
provenance, is scored once and can be scored again elsewhere. The plan gets two more fields::

    "merged_from": [{"run": <directory name>, "plan_sha256": ..., "item_ids": [the items taken from it]}, ...]
    "merge_mismatch": {<plan field>: {<directory name>: <value>}}     only when differences were allowed

The parts are only read. A merged run cannot be resumed; complete the parts and merge again.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Mapping, Sequence

from duplexcua.scoring.judge import JUDGE_RECORD

from .batch import DONE, LEDGER_FILE, LOCK_FILE, META_FILE, TRIALS_DIR, WORK_DIR, item_state, run_lock
from .plan import PLAN_FILE, read_plan, write_plan

PREFER = ("latest", "first")
JUDGE_CACHE = "scores/judge/cache"
# What scoring needs to be one value: never negotiable.
FIXED = ("suite", "language", "voice")
# What makes two runs the same evaluation; a difference is refused unless it is explicitly allowed.
COMPARED = ("adapter", "model_config_sha256", "platform_profile_sha256", "item_cost_cap_usd", "environment",
            "voice_binding", "code_version", "code", "suite_size")
FIELD_NAMES = {"model_config_sha256": "model profile", "platform_profile_sha256": "platform profile",
               "environment": "environment package", "voice_binding": "voice assignment", "adapter": "protocol",
               "item_cost_cap_usd": "cost cap per item", "code_version": "duplexcua version",
               "dataset": "dataset revision"}


class MergeError(ValueError):
    """The runs cannot be combined as asked."""


def _dataset(plan: Mapping[str, Any]) -> Any:
    """What identifies the data: the digest of its checksum list, else the commit. The name a revision was
    asked for by (a branch, a tag) does not matter."""
    record = plan.get("dataset") or {}
    return record.get("sha256sums_sha256") or record.get("commit")


def _facts(plan: Mapping[str, Any]) -> dict[str, Any]:
    return {**{name: plan.get(name) for name in FIXED + COMPARED}, "dataset": _dataset(plan)}


def _short(value: Any) -> str:
    if isinstance(value, Mapping):
        package = value.get("package") or {}
        value = package.get("lock_sha256") or hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    text = str(value)
    return text[:12] if len(text) == 64 else text


def mismatches(plans: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """``{plan field: {run: value}}`` of the fields in which the runs differ."""
    facts = {name: _facts(plan) for name, plan in plans.items()}
    fields = next(iter(facts.values()))
    return {field: {name: f[field] for name, f in facts.items()} for field in fields
            if any(f[field] != next(iter(facts.values()))[field] for f in facts.values())}


def _started(run: Path, item_id: str) -> str:
    """When the item's trial started (ISO time), empty without a result."""
    try:
        return str(json.loads((run / TRIALS_DIR / item_id / META_FILE).read_bytes()).get("started_utc") or "")
    except (OSError, ValueError):
        return ""


def choose(runs: Sequence[Path], plans: Mapping[str, Mapping[str, Any]], prefer: str | None) -> dict[str, Path]:
    """``{item id: the run it is taken from}``, in the order of the runs and their plans.

    An item of several runs needs ``prefer``. A run with a result for the item then goes before one without;
    among results ``first`` takes the run named first, ``latest`` the trial that started last."""
    holders: dict[str, list[Path]] = {}
    for run in runs:
        for item_id in plans[run.name]["item_ids"]:
            holders.setdefault(item_id, []).append(run)
    shared = [item_id for item_id, where in holders.items() if len(where) > 1]
    if shared and prefer is None:
        example = shared[0]
        raise MergeError(f"{len(shared)} item(s) are part of more than one run, for example {example} "
                         f"({', '.join(run.name for run in holders[example])}). Say which one counts: --prefer "
                         f"first (the run named first) or --prefer latest (the trial that started last)")
    out = {}
    for item_id, where in holders.items():
        done = [run for run in where if item_state(run / TRIALS_DIR / item_id)[0] == DONE] or where
        out[item_id] = max(done, key=lambda run: _started(run, item_id)) if prefer == "latest" else done[0]
    return out


def _link(source: str, target: str) -> None:
    try:
        os.link(os.path.realpath(source), target)
    except OSError:
        shutil.copy2(source, target)


def _origins(run: Path, plan: Mapping[str, Any], taken: Sequence[str]) -> list[dict[str, Any]]:
    """The ``merged_from`` entries of one part. The parts of a merged run are named themselves."""
    wanted = set(taken)
    plan_sha256 = hashlib.sha256((run / PLAN_FILE).read_bytes()).hexdigest()
    entries = plan.get("merged_from") or [{"run": run.name, "plan_sha256": plan_sha256, "item_ids": plan["item_ids"]}]
    kept = [{**entry, "item_ids": [i for i in entry["item_ids"] if i in wanted]} for entry in entries]
    return [entry for entry in kept if entry["item_ids"]]


def merge_runs(run_dirs: Sequence[str | os.PathLike[str]], out: str | os.PathLike[str], *, prefer: str | None = None,
               allow_mismatch: bool = False) -> dict[str, Any]:
    """Write the merged run directory ``out`` and return its plan. Raises :class:`MergeError` or
    :class:`~duplexcua.runner.plan.PlanError`, before anything is written."""
    runs, out = [Path(os.path.abspath(d)) for d in run_dirs], Path(out)
    if len(runs) < 2:
        raise MergeError("merging needs at least two run directories")
    if len({run.name for run in runs}) != len(runs):
        raise MergeError("two of the runs have the same directory name (or one is named twice); the names identify the "
                         "parts of a merged run, so they must differ")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise MergeError(f"{out} already exists and is not empty. Choose a new or empty directory with --out")
    if any(run == Path(os.path.abspath(out)) or run in Path(os.path.abspath(out)).parents for run in runs):
        raise MergeError(f"{out} lies inside one of the runs. Choose another directory with --out")
    plans = {run.name: read_plan(run) for run in runs}
    different = mismatches(plans)
    fixed = [name for name in FIXED if name in different]
    if fixed or (different and not allow_mismatch):
        lines = [f"  {FIELD_NAMES.get(name, name)}: " + ", ".join(f"{run} has {_short(value)}" for run, value in values.items())
                 for name, values in different.items() if name in fixed or not fixed]
        raise MergeError("the runs were made under different conditions and are not one result:\n" + "\n".join(lines) + (
            "\nRuns that differ in this cannot be merged" if fixed else
            "\nMerge them only if the difference cannot matter: --allow-mismatch records it in the merged plan"))
    chosen = choose(runs, plans, prefer)
    first = plans[runs[0].name]
    origins = [entry for run in runs for entry in
               _origins(run, plans[run.name], [i for i, where in chosen.items() if where == run])]
    if len({entry["run"] for entry in origins}) != len(origins):
        raise MergeError("two parts have the same directory name; the names identify the parts of a merged run")
    differences = dict(different)
    for name, plan in plans.items():
        if plan.get("merge_mismatch"):
            differences.setdefault("earlier_merge", {})[name] = plan["merge_mismatch"]
    plan = {**{k: v for k, v in first.items() if k not in ("merged_from", "merge_mismatch")},
            "tasks": "merged", "item_ids": list(chosen), "merged_from": origins,
            **({"merge_mismatch": differences} if differences else {}),
            "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    with ExitStack() as locks:
        for run in runs:
            if (run / LOCK_FILE).is_file() and os.access(run / LOCK_FILE, os.W_OK):
                locks.enter_context(run_lock(run))
        (out / TRIALS_DIR).mkdir(parents=True, exist_ok=True)
        for item_id, run in chosen.items():
            source = run / TRIALS_DIR / item_id
            if source.is_dir():
                shutil.copytree(source, out / TRIALS_DIR / item_id, copy_function=_link,
                                ignore=shutil.ignore_patterns(WORK_DIR))
        with open(out / LEDGER_FILE, "w", encoding="utf-8") as ledger:
            for run in runs:
                if (run / LEDGER_FILE).is_file():
                    ledger.write((run / LEDGER_FILE).read_text(encoding="utf-8"))
        _keep_judge_answers(runs, out)
        write_plan(out, plan)
    return plan


def _keep_judge_answers(runs: Sequence[Path], out: Path) -> None:
    """Copy the parts' stored judge answers; when all of them were judged by one judge, also say which."""
    records = set()
    for run in runs:
        for answer in sorted((run / JUDGE_CACHE).glob("*.json")):
            (out / JUDGE_CACHE).mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(answer, out / JUDGE_CACHE / answer.name)
        if (run / JUDGE_RECORD).is_file():
            records.add((run / JUDGE_RECORD).read_text(encoding="utf-8"))
    if len(records) == 1:
        (out / JUDGE_RECORD).parent.mkdir(parents=True, exist_ok=True)
        (out / JUDGE_RECORD).write_text(records.pop(), encoding="utf-8")


def unfinished(run_dir: str | os.PathLike[str], plan: Mapping[str, Any]) -> list[str]:
    """The items of a run that have no result."""
    return [i for i in plan["item_ids"] if item_state(Path(run_dir) / TRIALS_DIR / i)[0] != DONE]
