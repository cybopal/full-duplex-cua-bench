"""Score a run directory: every planned item, then the metrics.

Scoring reads ``plan.json``, ``trials/<item>/`` (trace, final state, metadata,
observations, failed attempts) and the dataset. Results go to ``scores/``.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

from ..api import Report, Verdict
from ..tasks import Dataset
from . import interjections, metrics, settle
from .judge import Judge, JudgeConfig, atomic_write, write_judge_record
from .model import RunInfo
from .suites import macos, web
from .trial import TRACE_FILE, Trial

REPORT_VERSION = 2
SUITES = {web.SUITE: web, macos.SUITE: macos}


@dataclass
class RunScore:
    """Result of scoring one run."""

    plan: Mapping[str, Any]
    rows: list[Verdict]
    metrics: dict[str, Any]
    by_type: list[dict[str, Any]]
    interjections: dict[str, Any]
    judge_log: list[dict[str, Any]]
    judge: JudgeConfig
    bounds: dict[str, list]
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """``complete``, or ``incomplete`` while an item has no row or waits for the judge."""
        return "incomplete" if self.errors or any(settle.is_open(r) for r in self.rows) else "complete"

    def report(self) -> Report:
        """The report. ``metrics`` is None unless the result is complete; ``bounds`` stands in for it."""
        plan = self.plan
        complete = self.status == "complete"
        total = plan.get("suite_size")
        planned = len(plan["item_ids"])
        statuses = Counter(q["status"] for q in self.judge_log)
        return {"version": REPORT_VERSION, "suite": plan["suite"], "language": plan["language"],
                "voice": plan["voice"], "system": plan.get("system"), "adapter": plan.get("adapter"),
                "status": self.status, "items": len(self.rows),
                "selection": {"planned": planned, "suite_size": total,
                              "subset": planned < total if total is not None else None},
                "judge": {"mode": self.judge.mode, "model": self.judge.model if self.judge.mode != "off" else None,
                          "questions": len(self.judge_log), **dict(sorted(statuses.items()))},
                "metrics": {name: self.metrics[name] for name in metrics.HEADLINE} if complete else None,
                "bounds": None if complete else self.bounds,
                "waiting_for_judge": {"items": sum(settle.is_open(r) for r in self.rows),
                                      "questions": settle.waiting_counts(self.rows)},
                "insufficient_evidence": settle.settled_counts(self.rows),
                "counts": {k: v for k, v in self.metrics.items() if k not in metrics.HEADLINE},
                "by_type": self.by_type, "interjections": self.interjections,
                "open_items": [{"item_id": r["item_id"], "waiting_for": r["waiting_for"]} for r in self.rows
                               if settle.is_open(r)],
                "errors": self.errors}


def read_plan(run_directory: Path) -> dict[str, Any]:
    plan = json.loads((run_directory / "plan.json").read_bytes())
    for name in ("suite", "language", "voice", "item_ids"):
        if name not in plan:
            raise ValueError(f"plan.json lacks {name!r}")
    if plan["suite"] not in SUITES:
        raise ValueError(f"no scorer for suite {plan['suite']!r}")
    ids = plan["item_ids"]
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise ValueError("plan.json item_ids must be a non-empty list of unique ids")
    return plan


def score_run(run_directory: str | Path, *, dataset: Dataset | None = None, judge: JudgeConfig | None = None,
              plan: Mapping[str, Any] | None = None, on_error: str = "raise") -> RunScore:
    """Score every planned item of a run and compute the metrics.

    ``on_error="record"`` keeps going when one item cannot be scored and reports it in
    ``errors`` (its row is missing); the default raises. ``plan`` overrides ``plan.json``.
    """
    if on_error not in ("raise", "record"):
        raise ValueError("on_error must be 'raise' or 'record'")
    run_directory = Path(run_directory)
    plan = dict(plan) if plan is not None else read_plan(run_directory)
    suite = SUITES[plan["suite"]]
    dataset = dataset or Dataset()
    tables = suite.Tables.load(dataset, plan["language"])
    run = RunInfo(name=run_directory.name, system=plan.get("system") or run_directory.name,
                  language=plan["language"], voice=plan["voice"], adapter=plan.get("adapter"))
    reviewer = Judge(judge or JudgeConfig(), run_directory / "scores" / "judge" / "cache", tables.judge_prompts,
                     tables.sensitive_field)
    # Stored judge answers are bound to the run a trial comes from; a merged run keeps those names.
    origins = {item_id: source["run"] for source in plan.get("merged_from") or () for item_id in source["item_ids"]}
    rows: list[Verdict] = []
    errors: dict[str, str] = {}
    for item_id in plan["item_ids"]:
        try:
            if item_id not in tables.cards:
                raise ValueError(f"unknown item {item_id}")
            card = tables.cards[item_id]
            directory = run_directory / "trials" / item_id
            if (directory / TRACE_FILE).is_file():
                origin = replace(run, name=origins.get(item_id, run.name))
                row = suite.score_trial(Trial.load(directory, card), origin, tables, reviewer)
            else:
                row = suite.score_unfinished(card, directory, run)
            settle.settle(row, settle.waiting_questions(reviewer.log, item_id))
            rows.append(row)
        except Exception as exc:
            if on_error == "raise":
                raise
            errors[item_id] = f"{type(exc).__name__}: {exc}"
    exempt = tables.response_exempt
    totals, by_type = metrics.compute(rows, exempt)
    return RunScore(plan=plan, rows=rows, metrics=totals, by_type=by_type,
                    interjections=interjections.summarize(rows, suite.INTERJECTION_TIMING),
                    judge_log=reviewer.log, judge=reviewer.config, bounds=metrics.bounds(rows, totals, exempt),
                    errors=errors)


def write_scores(run_directory: str | Path, score: RunScore) -> Path:
    """Write ``scores/verdicts.jsonl``, ``scores/report.json``, ``scores/judge/requests.jsonl`` and, when a judge
    was used, ``scores/judge/judge.json``."""
    out = Path(run_directory) / "scores"
    (out / "judge").mkdir(parents=True, exist_ok=True)

    def lines(values):
        return lambda f: f.writelines(json.dumps(v, ensure_ascii=False, allow_nan=False) + "\n" for v in values)

    atomic_write(out / "verdicts.jsonl", lines(score.rows))
    atomic_write(out / "judge" / "requests.jsonl", lines(score.judge_log))
    if score.judge.mode != "off":
        write_judge_record(run_directory, score.judge)
    atomic_write(out / "report.json", lambda f: json.dump(score.report(), f, ensure_ascii=False, indent=1))
    return out
