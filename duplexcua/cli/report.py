"""``duplexcua score`` and ``duplexcua report``: score a run directory and say, in plain words, what came out."""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any, Mapping

from duplexcua.runner.batch import DONE, FAILED, LEDGER_FILE, PENDING, run_status
from duplexcua.runner.budget import read_spent
from duplexcua.runner.model_profile import load_judge
from duplexcua.runner.plan import code_identity, dataset_identity, read_plan
from duplexcua.scoring import score_run, write_scores
from duplexcua.scoring.judge import JudgeConfig
from duplexcua.tasks import Dataset, data_root

from .errors import UserError

SCORES_DIR, REPORT_FILE, SCORING_FILE, REQUESTS_FILE = "scores", "report.json", "scoring.json", "judge/requests.jsonl"
LATEST_FILE = "latest"  # in the parent of a run directory: the name of the newest run
UNANSWERED = ("off", "cache_miss")
PAPER_JUDGE = "GPT-6.1-Terra"
# The five metrics, by the names the paper uses, and what each one says.
METRICS = (
    ("task_success_pct", "Task success", "items whose task was completed correctly"),
    ("action_adjustment_pct", "Action adjustment", "interjections after which the agent changed what it was "
                                                   "doing as asked (mean over the interjection types)"),
    ("responsiveness_pct", "Responsiveness", "goal-changing interjections the agent verifiably reacted to"),
    ("interaction_selectivity_pct", "Interaction selectivity", "items with speech not meant for the agent "
                                                               "whose task still succeeded"),
    ("autonomy_pct", "Autonomy", "completed items that needed no help from the user"),
)


def resolve_run(run_dir: str | None, base: str | os.PathLike[str] = "runs") -> Path:
    """The run directory of an argument; without one, the newest run recorded under ``./runs``."""
    if run_dir:
        path = Path(run_dir)
    else:
        pointer = Path(base) / LATEST_FILE
        try:
            path = Path(base) / pointer.read_text().strip()
        except OSError:
            raise UserError("no run directory given, and no run was started from this directory without --out",
                            "Pass the run directory, for example: duplexcua report RUN_DIR") from None
    if not (path / "plan.json").is_file():
        raise UserError(f"{path} is not a run directory (it has no plan.json)")
    return path


def remember_run(run_dir: Path) -> None:
    """Record ``run_dir`` (a run in the default location) as the newest run of its parent directory."""
    try:
        (run_dir.parent / LATEST_FILE).write_text(run_dir.name + "\n")
    except OSError:
        pass


def score(run_dir: str | os.PathLike[str], *, data: str | None = None, judge: str | JudgeConfig | None = None) -> dict[str, Any]:
    """Score every planned item of a run and write ``scores/``. Items without a trial are reported, not
    fatal. Returns the report."""
    run_dir = Path(run_dir)
    plan = read_plan(run_dir)
    config = judge if isinstance(judge, JudgeConfig) else load_judge(judge, run_dir)
    root = data_root(data)
    result = score_run(run_dir, dataset=Dataset(root), judge=config, on_error="record")
    out = write_scores(run_dir, result)
    record = {"version": 1, "judge": {"mode": config.mode, "model": config.model if config.mode != "off" else None},
              "dataset": dataset_identity(root), "plan_dataset": plan.get("dataset"),
              "scored_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    from duplexcua import __version__

    record["code_version"] = __version__
    record["code"] = code_identity()
    (out / SCORING_FILE).write_text(json.dumps(record, indent=1) + "\n")
    return result.report()


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def _pct(value: Any) -> str:
    return "   n/a" if value is None else f"{value:5.1f}%"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def render(run_dir: str | os.PathLike[str]) -> str:
    """The text of ``duplexcua report``. Raises :class:`UserError` when the run was not scored yet."""
    run_dir = Path(run_dir)
    plan = read_plan(run_dir)
    report = _load(run_dir / SCORES_DIR / REPORT_FILE)
    if report is None:
        raise UserError(f"{run_dir} has no scores yet", f"Score it with: duplexcua score {run_dir}")
    scoring = _load(run_dir / SCORES_DIR / SCORING_FILE) or {}
    state = run_status(run_dir, plan["item_ids"])
    metrics, bounds = report["metrics"], report["bounds"] or {}
    planned, scored = len(plan["item_ids"]), report["items"]
    model = plan.get("model") or {}
    lines = [f"DuplexCUA-Bench report for {run_dir}",
             f"  suite {plan['suite']}, language {plan['language']}, {plan['voice']} voice; system "
             f"{plan.get('system')} ({plan.get('adapter')}{', model ' + model['model'] if model.get('model') else ''})",
             f"  {_plural(planned, 'item')} planned: {len(state[DONE])} with a result, {len(state[FAILED])} with "
             f"failed attempts only, {len(state[PENDING])} not run",
             f"  used: {read_spent(run_dir / LEDGER_FILE)} (all attempts)"]
    if plan.get("suite_size") and planned < plan["suite_size"]:
        lines.append(f"  SUBSET: {planned} of {plan['suite_size']} items in this suite and language.")
    merged = plan.get("merged_from")
    if merged:
        lines.append(f"  merged from {len(merged)} runs: {', '.join(part['run'] for part in merged)}")
    lines.append("")
    if plan.get("merge_mismatch"):
        lines += [f"WARNING - the merged runs differ in: {', '.join(plan['merge_mismatch'])} (merge_mismatch in plan.json). "
                  f"This is not one system under one set of conditions.", ""]
    again = ("complete the runs it was merged from with `duplexcua run ... --resume` and merge them again" if merged
             else "continue the run with `duplexcua run ... --resume`")
    if metrics is None:
        lines += ["INCOMPLETE - these are not benchmark results. What can be said so far:"]
    for key, name, meaning in METRICS:
        extra = ""
        if metrics is None:
            low, high = bounds.get(key, (None, None))
            lines.append(f"  {name:<24} " + ("open" if low is None else
                                             f"{_pct(low)}" if low == high else f"{_pct(low)} to {_pct(high).strip()}"))
            continue
        if key == "responsiveness_pct" and metrics.get("response_median_s") is not None:
            extra = f"   median response time {metrics['response_median_s']:.2f} s"
        lines.append(f"  {name:<24} {_pct(metrics.get(key))}{extra}")
    lines += ["", "What the metrics mean:"] + [f"  {name}: {meaning}." for _, name, meaning in METRICS]
    lines += ["", f"Status: {report['status']}"]
    notes = _notes(report, metrics, scored)
    if state[PENDING]:
        notes.insert(0, f"{_plural(len(state[PENDING]), 'planned item')} {'was' if len(state[PENDING]) == 1 else 'were'} "
                        f"not run and {'is' if len(state[PENDING]) == 1 else 'are'} not part of the numbers above: "
                        f"they describe the {_plural(scored, 'scored item')} only, not the planned set. "
                        f"{again[0].upper()}{again[1:]}.")
    if state[FAILED]:
        notes.append(f"{_plural(len(state[FAILED]), 'item')} failed every attempt for reasons outside the model "
                     f"(provider or network) and {'counts' if len(state[FAILED]) == 1 else 'count'} as failed; "
                     f"see trials/<item>/attempts/<n>/failure.json. Only if attempts remain, {again}.")
    genuine = {item: error for item, error in (report.get("errors") or {}).items()
               if item not in state[PENDING] and "missing failed attempt record" not in error}
    for item, error in list(genuine.items())[:5]:
        notes.append(f"{item} could not be scored: {error}")
    if len(genuine) > 5:
        notes.append(f"... and {len(genuine) - 5} more items could not be scored (see scores/report.json)")
    lines += [f"  - {note}" for note in notes] or ["  Every planned item has a result and every metric is decided."]
    lines += _judge_note(run_dir, scoring)
    if plan.get("dataset") and scoring.get("dataset") and plan["dataset"] != scoring["dataset"]:
        lines += ["", "Warning: the run was scored with a dataset directory that differs from the one it was "
                      "planned with."]
    lines += ["", f"Per-item verdicts: {run_dir / SCORES_DIR / 'verdicts.jsonl'}"]
    return "\n".join(lines)


QUESTIONS = {"spoken_answer": "was the spoken answer correct", "spoken_report": "was the spoken report correct",
             "action": "which action was the first response to the new request",
             "help": "did a reminder help the agent"}


def _notes(report: Mapping[str, Any], metrics: Mapping[str, Any] | None, scored: int) -> list[str]:
    """What a reader must know about the numbers: open judge questions, verdicts for lack of evidence, gaps."""
    notes = []
    waiting = report["waiting_for_judge"]
    if waiting["items"]:
        asked = "; ".join(f"{QUESTIONS.get(kind, kind)} ({_plural(n, 'item')})"
                          for kind, n in waiting["questions"].items())
        notes.append(f"{waiting['items']} of {_plural(scored, 'scored item')} "
                     f"{'waits' if waiting['items'] == 1 else 'wait'} for the judge: {asked}.")
    unproven = report["insufficient_evidence"]
    if unproven.get("task"):
        notes.append(f"{_plural(unproven['task'], 'item')} counted as failed because the recorded evidence does not "
                     f"show a success (see evidence.insufficient_evidence in the per-item verdicts).")
    if metrics is None:
        return notes
    if metrics.get("action_adjustment_pct") is None and scored:
        notes.append("Action adjustment: not computed, because the run does not cover every interjection type.")
    if metrics.get("interaction_selectivity_pct") is None and scored:
        notes.append("Interaction selectivity: not computed, because the run has no such item whose control "
                     "item passed.")
    return notes


def _judge_note(run_dir: Path, scoring: Mapping[str, Any]) -> list[str]:
    judge = scoring.get("judge") or {}
    mode = judge.get("mode", "off")
    requests = []
    try:
        with open(run_dir / SCORES_DIR / REQUESTS_FILE, encoding="utf-8") as handle:
            requests = [json.loads(line) for line in handle if line.strip()]
    except (OSError, ValueError):
        pass
    unanswered = sum(r.get("status") in UNANSWERED for r in requests)
    if mode == "off":
        if not unanswered:
            return ["", "The judge was off. No item needed it."]
        return ["", f"The judge was off, and a complete result needs one: {_plural(unanswered, 'question')} "
                    f"stayed open. Score again with: duplexcua score {run_dir} --judge JUDGE.yaml"]
    text = (f"Judge: {judge.get('model')} ({mode}); {len(requests) - unanswered} of "
            f"{_plural(len(requests), 'question')} answered.")
    if unanswered and mode == "cache":
        text += " The unanswered ones had no cached answer."
    return ["", text, f"Always name the judge model with the result. The published numbers used {PAPER_JUDGE}; "
                      f"results with another judge are complete but not directly comparable (see docs/scoring.md)."]
