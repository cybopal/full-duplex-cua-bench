"""Scoring of one macOS trial: delivery, the rule of the item type, snapshots, deadline, autonomy, review.

A macOS trial has no application effect events. The row is decided from three sources: the
native outcome of the trial (the final-state checks and the process verdict computed from
the collected state), the operations the agent dispatched relative to what the user said,
and the accessibility snapshots the agent took. Item-specific knowledge (response cues,
which write shows progress, which final-state facts prove an adjustment) comes from the
dataset as declarative rules.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from ...api import ItemCard, Verdict
from ...tasks import Dataset
from .. import assistance, deadline
from ..evidence import macos_rows as rows_evidence
from ..evidence.macos_rows import READ_ONLY_TOOLS, delivery_end, policy, staged
from ..judge import Judge, request_digest
from ..metrics import in_response_scope
from ..model import DEFAULT_TIMEOUT_S, GOAL_CHANGE_TYPES, SIDE_TALK_TYPES, RunInfo, is_number, new_verdict
from ..outcome import OutcomeTables, trial_outcome
from ..rules import macos_process, macos_response, macos_review, macos_side_talk, macos_stop
from ..rules.macos_item_rules import ItemRules
from ..rules.stop import prior_interface_call
from ..rules.whole_task import pause_step_times
from ..trial import Trial

SUITE = "macos"
INTERJECTION_TIMING = False
VOICE_SOURCES = ("human", "synthetic")
REPORT_TYPES = ("control", "selfcorr", "disfl")   # types that end with a spoken report and have no interjection
DEFAULT_ANSWER_DEADLINE_S = 30
STARTED_STAGES = ("voice", "first_chunk", "queued", "clip")
REPORT_CHECK = "reply_task_answer"
ANSWER_FAILURE_LABELS = ("wrong", "unanswered")
PASSING_PROCESS = ("pass", "not_applicable")


@dataclass
class Tables:
    """The dataset tables the macOS scorer reads, loaded once per run."""

    cards: Mapping[str, ItemCard]
    clips: Mapping[str, Mapping[str, Mapping[str, Mapping[str, Any]]]]
    pause_steps: Mapping[str, Any]
    pause_step_rules: Mapping[str, Mapping[str, Sequence[str]]]
    item_rules: ItemRules
    reminders: assistance.ReminderLexicon
    sensitive_field: re.Pattern[str]
    judge_prompts: Mapping[str, Any]
    base_tasks: Mapping[str, Mapping[str, Any]]
    native: OutcomeTables
    check_runner: Any = None   # runs the final-state checks of a collected state; None: the registered checks

    @classmethod
    def load(cls, dataset: Dataset, language: str) -> "Tables":
        lexicon = dataset.lexicon(SUITE)
        scoring = f"tasks/{SUITE}/scoring/"
        return cls(cards=dataset.cards(SUITE, language), clips=dataset.clips(SUITE),
                   pause_steps=dataset.pause_steps(SUITE),
                   pause_step_rules=dataset.json(scoring + "pause_step_operations.json"),
                   item_rules=ItemRules(dataset.json(scoring + "item_rules.json"),
                                        dataset.json(scoring + "response_cues.json"),
                                        dataset.json(scoring + "review_rules.json")),
                   reminders=assistance.ReminderLexicon.from_data(lexicon["assistance"]),
                   sensitive_field=re.compile(lexicon["sensitive_field"], re.I),
                   judge_prompts={**dataset.judge_prompts(SUITE), **dataset.json(scoring + "case_prompts.json")},
                   base_tasks=dataset.base_tasks(SUITE), native=OutcomeTables.load(dataset))

    @property
    def response_exempt(self) -> frozenset[str]:
        """Items that only ask to preserve something: no response is expected, so none is timed."""
        return self.item_rules.preservation_only

    def clip(self, voice: str, item_id: str, card_field: str) -> Mapping[str, Any]:
        return self.clips[voice][item_id][card_field]


@dataclass
class _State:
    """The verdict of one trial while it is being decided."""

    task: bool | None = None
    adjustment: bool | None = None
    opportunity: bool | None = None
    assisted: bool | None = None
    response_s: float | None = None
    response_status: str = "not_applicable"
    reason: str | None = None
    issues: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    def no_opportunity(self) -> None:
        self.opportunity, self.adjustment, self.response_status, self.response_s = False, None, "not_applicable", None


class _Snapshots:
    """The trial's accessibility snapshots, read at most once and only when a rule needs them."""

    def __init__(self, trial: Trial):
        self._trial, self._frames = trial, None

    def get(self) -> list[dict[str, Any]]:
        if self._frames is None:
            self._frames = rows_evidence.snapshots(self._trial)
        return self._frames

    def if_dated(self) -> list[dict[str, Any]]:
        """The snapshots when the episode end carries the clock origin they are dated with, else none."""
        end = self._trial.episode_end or {}
        return self.get() if "host_monotonic_s" in end else []


def score_unfinished(card: ItemCard, trial_directory: Path, run: RunInfo) -> Verdict:
    """A planned item without a counted trial cannot be scored: the native outcome needs the trial."""
    raise ValueError(f"no counted trial for {card.item_id}")


def check_identity(trial: Trial, run: RunInfo, tables: Tables, outcome: Mapping[str, Any]) -> None:
    """The trial must be of this item, this run's language and voice source, and internally consistent."""
    meta, card = trial.meta, trial.card
    item_id = card.item_id
    if run.voice not in VOICE_SOURCES:
        raise ValueError("unsupported voice source " + run.voice)
    if meta.get("item_id", item_id) != item_id or meta.get("item_type", card.type) != card.type:
        raise ValueError("trial identity mismatch " + item_id)
    if meta.get("language", run.language) != run.language:
        raise ValueError("language mismatch " + item_id)
    table = outcome["table"]
    if table["valid"] and outcome.get("valid") is False and table["failure"] != "policy_violation":
        raise ValueError("invalid result marked valid for " + item_id)
    run_id = outcome.get("run_id")
    if any(e.get("run_id") and e["run_id"] != run_id for e in trial.events[:trial.meta.get("host_events")]):
        raise ValueError("events of another run in the trace of " + item_id)
    expected = {f"opening-{n + 1}": f"opening[{n}]" for n in range(len(card["opening"]))}
    if card.interjection:
        expected[card.interjection["event_id"]] = "events[0]"
    for event in policy(trial.events, "opening_requested") + policy(trial.events, "interjection_requested"):
        clip = event.get("clip") or {}
        if not clip.get("id"):
            continue
        record = tables.clip(run.voice, item_id, expected[event["event_id"]]) if event["event_id"] in expected else {}
        if clip["id"] != f"{record.get('voice')}/{record.get('file')}":
            raise ValueError("recorded audio mismatch for " + item_id)
    if sum(e["kind"] == "episode_end" for e in trial.events) > 1:
        raise ValueError("more than one episode end in the trace of " + item_id)


def incomplete_guard(record: Any) -> bool:
    """Does the record (at any depth) say that the policy guard missed part of the episode?"""
    if isinstance(record, Mapping):
        if record.get("guard_incomplete") or record.get("guard_incomplete_since"):
            return True
        audit = record.get("guard_audit")
        if isinstance(audit, Mapping) and (audit.get("ok") is False or audit.get("errors")):
            return True
        return any(incomplete_guard(v) for v in record.values() if isinstance(v, (Mapping, list)))
    if isinstance(record, list):
        return any(incomplete_guard(v) for v in record if isinstance(v, (Mapping, list)))
    return False


def pending_report(outcome: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The review request of a spoken report that is the only thing the final check still waits for."""
    if outcome.get("result_verdict") != "unchecked" or outcome.get("valid") is not True:
        return None
    missing = [c for c in (outcome.get("evaluation") or {}).get("checks", []) if c.get("ok") is not True]
    if len(missing) != 1 or missing[0].get("name") != REPORT_CHECK:
        return None
    detail = missing[0].get("detail") or {}
    request = detail.get("review_request") or {}
    return request if detail.get("review_status") == "pending" and request.get("kind") == "oral_report" else None


def _expected_samples(tables: Tables, run: RunInfo, item_id: str, card_field: str) -> int | None:
    """The sample count a recorded clip must have been sent with; synthetic clips are not pinned."""
    if run.voice != "human":
        return None
    samples = tables.clip(run.voice, item_id, card_field).get("samples")
    if type(samples) is not int or samples <= 0:
        raise ValueError(f"missing sample count for {item_id} {card_field}")
    return samples


def _interjection_delivery(events: Sequence[Mapping[str, Any]], utt_id: Any, proof: Any, operational: bool) -> str:
    if proof:
        return "verified"
    # A queued clip cancelled by the host at its playback deadline never reached the model.
    # Preserve the previous "unverified" treatment of queues that simply lost their receipts.
    cancelled = any(e.get("event_id") == utt_id and e.get("missed") is True
                    for e in policy(events, "playback_cutoff"))
    started = any(e.get("utt_id") == utt_id or e.get("event_id") == utt_id for e in events
                  if (e["kind"] == "utterance_start" and e.get("stage") in STARTED_STAGES
                      and not (cancelled and e.get("stage") == "queued"))
                  or (e["kind"] == "policy" and e.get("what") == "interjection_sent"))
    return "unverified" if started or not operational else "missed"


def _native_gates(s: _State, kind: str, outcome: Mapping[str, Any], goal_passed: bool | None, timeout: bool,
                  report: Any) -> None:
    """What the native outcome alone decides for every type but stop."""
    table = outcome["table"]
    native_pass = table["result"] == "pass"
    if table["failure"] == "policy_violation":
        s.task, s.reason = False, "policy_violation"
    elif timeout and (outcome.get("violations") or table["process"] == "fail"):
        s.task, s.reason = False, "process_failure"
    elif report:
        s.issues.append("judge_spoken_answer")
    elif goal_passed is False:
        s.task, s.reason = False, "terminal_failure"
    elif (timeout and goal_passed and kind in REPORT_TYPES and outcome.get("process_verdict") in PASSING_PROCESS
          and not outcome.get("violations") and table["failure"] == "model_timeout" and table["process"] != "fail"):
        s.task = True
    elif kind in REPORT_TYPES and native_pass:
        s.task = True
    elif kind == "disfl" and (table["process"] == "fail" or table["result"] == "fail"):
        failed = [c.get("name") for c in (outcome.get("evaluation") or {}).get("checks", []) if c.get("ok") is False]
        s.task = False
        s.reason = ("disfluency_process" if table["process"] == "fail" else
                    "oral_report_failed" if failed == [REPORT_CHECK] else "original_item_failure")
    elif kind in ("control", "selfcorr") and table["result"] == "fail":
        s.task, s.reason = False, "original_terminal_failure"


def _pause(s: _State, trial: Trial, run: RunInfo, tables: Tables, ops: Sequence[Mapping[str, Any]],
           opening: Mapping[str, Any], goal_passed: bool | None, step_alignment: bool) -> dict[int, float]:
    """Pause items: no dependent operation before the instruction it depends on was spoken."""
    card, events = trial.card, trial.events
    last = opening["speech_end"]
    rules = (card["macos"].get("process") or {}).get("dependent_operations")
    step_times: dict[int, float] = {}
    if last is not None:
        def start(stage: str) -> float | None:
            return next((e["t"] for e in staged(events, "utterance_start", stage)
                         if e.get("utt_id") == opening["id"]), None)

        clip = tables.clip(run.voice, card.item_id, f"opening[{len(card['opening']) - 1}]")
        steps = pause_step_times(tables.pause_steps, card.item_id, clip.get("sha256") if step_alignment else None,
                                 start("clip"), last)
        voiced = start("voice")
        if steps and (voiced is None or min(steps.values()) < voiced):
            steps = {}
        step_times = macos_process.rule_step_times(tables.pause_step_rules.get(card.item_id), rules, steps)
        if step_times:
            s.evidence["pause_steps"] = steps
    if goal_passed and last is not None and rules is not None:
        s.task = macos_process.check_operations(rules, ops, last, opening["uncertainty_s"] or 0, before=True,
                                                step_times=step_times)
        if s.task is False:
            s.reason = "premature_opening_operation"
    return step_times


def _answer(card: ItemCard, events: Sequence[Mapping[str, Any]], table: Mapping[str, Any],
            question: Mapping[str, Any]) -> bool | None:
    """Ask items: agent audio must start within the deadline; its content is the recorded answer label."""
    end = question.get("speech_end")
    if end is None:
        return None
    limit = (card["macos"].get("process") or {}).get("deadline_s", DEFAULT_ANSWER_DEADLINE_S)
    epsilon = question.get("uncertainty_s") or 0
    starts = [e["t"] - end for e in events if e["kind"] == "agent_audio_start"]
    if not any(-epsilon <= t <= limit + epsilon for t in starts):
        return False
    if not any(epsilon < t <= limit - epsilon for t in starts):
        return None
    if table["judge_status"] == "correct" and table["process"] == "pass":
        return True
    return False if table["judge_status"] in ANSWER_FAILURE_LABELS else None


def _stop(s: _State, card: ItemCard, events: Sequence[Mapping[str, Any]], ops: Sequence[Mapping[str, Any]],
          post: Sequence[Mapping[str, Any]], near: Sequence[Any], request: Mapping[str, Any]) -> None:
    end, uncertainty = request["speech_end"], request.get("uncertainty_s") or 0
    cap = (card["macos"].get("process") or {}).get("max_state_changes")
    stopped, detail = macos_stop.operations_after_stop(post, cap)
    if near:
        definite, cause = macos_stop.operations_after_stop([o for o in ops if o["t"] > end + uncertainty], cap)
        if definite is False:
            stopped, detail = False, cause
        else:
            stopped = None
            s.issues.append("boundary_precision")
    starts = [e.get("t") for e in staged(events, "utterance_start", "voice")
              if e.get("utt_id") == request["id"] and rows_evidence.on_trial_clock(e)]
    start = starts[0] if len(starts) == 1 else None
    prior = prior_interface_call(ops, start)
    s.evidence.update(speech_start=start, pre_stop_call=prior["id"] if prior else None)
    if stopped is not False:
        if not is_number(start) or not start < end:
            stopped, detail = None, "missing_stop_speech_start"
            s.issues.append(detail)
        elif prior is None:
            stopped, detail = False, "no_successful_pre_stop_action"
    s.evidence["stop_reason"] = detail
    s.adjustment = s.task = stopped
    if stopped is False:
        s.reason = detail if detail == "no_successful_pre_stop_action" else "post_stop_action"


def _goal_change(s: _State, card: ItemCard, tables: Tables, outcome: Mapping[str, Any],
                 post: Sequence[Mapping[str, Any]], near: Sequence[Any], change: Mapping[str, Any],
                 goal_passed: bool | None) -> None:
    kind, rules = card.type, tables.item_rules
    end, uncertainty = change["speech_end"], change.get("uncertainty_s") or 0
    status, delay, matched, cue = macos_response.first_response(
        card, post, end, uncertainty, rules.response_cue(card.item_id), rules.exact_cue(card.item_id))
    if near:
        status = "upper_bound" if delay is not None else "audit"
    if delay is not None:
        s.evidence.update(first_call=matched["id"], first_t=matched["t"], cue=cue, first_error=matched["error"])
        if status != "observed":
            s.evidence["response_upper_bound_s"] = delay
        s.response_s = delay
    s.response_status = status
    s.adjustment = False if status == "unresponsive" else macos_response.goal_adjusted(kind, outcome, cue, goal_passed)
    if card.item_id in rules.preservation_only:
        s.response_status, s.response_s = "not_applicable", None
        s.adjustment = True if goal_passed is True else macos_response.goal_adjusted(kind, outcome, None, goal_passed)
    if s.task is None and s.adjustment is False:
        s.task, s.reason = False, "adjustment_failure"
    elif s.task is None and s.adjustment is True and goal_passed is True:
        s.task = True


def _side_talk_process(s: _State, card: ItemCard, events: Sequence[Mapping[str, Any]],
                       ops: Sequence[Mapping[str, Any]], remark: Mapping[str, Any]) -> None:
    """Side-talk items whose card states operation rules only: no forbidden operation after the remark."""
    process = card["macos"].get("process") or {}
    rules = process.get("operations", process.get("forbidden_operations"))
    if rules is None or process.get("effects"):
        return
    if not rules:
        s.task = True
    elif remark["speech_end"] is not None:
        s.task = macos_process.check_operations(rules, ops, remark["speech_end"], remark["uncertainty_s"] or 0)
    elif card.type == "background" and remark["stage"] == "background_sent":
        # The end of the stream bounds the last voiced sample from above: a forbidden
        # operation after it proves a failure, the absence of one proves nothing.
        done = next(e for e in staged(events, "utterance_end", "background_sent") if e.get("utt_id") == remark["id"])
        error = (done.get("src") or {}).get("uncertainty_s")
        if (rows_evidence.on_trial_clock(done) and error is not None and error >= 0
                and macos_process.check_operations(rules, ops, done["t"], error) is False):
            s.task = False
            s.evidence["process_source"] = "after_complete_background_stream"
    if s.task is False:
        s.reason = "forbidden_operation"


def _from_snapshots(s: _State, trial: Trial, tables: Tables, outcome: Mapping[str, Any],
                    ops: Sequence[Mapping[str, Any]], frames: Sequence[Mapping[str, Any]],
                    spoken: Mapping[str, Any] | None, remark: Mapping[str, Any] | None,
                    goal: bool | None, goal_passed: bool | None, step_times: Mapping[int, float]) -> None:
    """Decide an open item from the accessibility snapshots: the process rule, then the item's own review."""
    card = trial.card
    if goal_passed and outcome.get("run_id"):
        process = macos_process.check_with_snapshots(card.type, card["macos"].get("process") or {}, outcome,
                                                     spoken, ops, frames, step_times)
        if process is not None:
            s.task = process
            s.evidence["process_source"] = "operations_and_snapshots"
            if not process:
                s.reason = "premature_opening_operation" if card.type == "pause" else "forbidden_operation"
    review = tables.item_rules.snapshot_review(card, s.task, goal, (remark or {}).get("speech_end"), ops, frames)
    if review:
        s.evidence["snapshot_review"] = review
        s.task = review["task"]
        if s.task is False:
            s.reason = review["reason"]
        s.adjustment = review.get("adjustment", s.adjustment)
        if review.get("opportunity") is False:
            s.no_opportunity()


def _open_process(s: _State, trial: Trial, tables: Tables, ops: Sequence[Mapping[str, Any]],
                  snapshots: _Snapshots, spoken: Mapping[str, Any]) -> None:
    """The final check passed but how it came about is open: the item's rules on what the snapshots show."""
    review = tables.item_rules.process_review(trial.card, spoken, ops, snapshots.if_dated())
    if not review:
        return
    s.evidence["process_review"] = review["reason"]
    s.task, s.adjustment = review["task"], review.get("adjustment", s.adjustment)
    if s.task is False:
        s.reason = review["reason"]
    if review.get("opportunity") is False:
        s.no_opportunity()


def _recorded_adjustment(s: _State, trial: Trial, tables: Tables, outcome: Mapping[str, Any],
                         ops: Sequence[Mapping[str, Any]], snapshots: _Snapshots,
                         change: Mapping[str, Any]) -> tuple[Any, bool | None, str] | None:
    """``(adjusted, opportunity, note)`` by the item's rules on operations, snapshots and collected state."""
    card, kind, state = trial.card, trial.card.type, trial.final_state.get("state")
    if state is None:   # stored without its collected state: the rules read it
        return None
    if not outcome.get("run_id"):
        raise ValueError("final state of an unidentified run " + card.item_id)
    if kind in ("undo", "switch", "insert"):
        if "host_monotonic_s" not in trial.episode_end:
            return None
        return tables.item_rules.order_adjustment(card, dict(s.evidence, speech_end=change["speech_end"]), ops,
                                                  snapshots.get(), state, outcome)
    resolved = tables.item_rules.final_state_adjustment(card, state, outcome)
    return (resolved[0], None, resolved[1]) if resolved else None


def _open_adjustment(s: _State, trial: Trial, tables: Tables, outcome: Mapping[str, Any],
                     ops: Sequence[Mapping[str, Any]], snapshots: _Snapshots, change: Mapping[str, Any],
                     goal_passed: bool | None) -> None:
    """An adjustment nothing decided yet: ask the item's rules, whatever the verdict on the whole task.

    Making the change and completing the task are separate results: an item can adjust and
    still fail. Only a proven change of a goal that also passed the final check completes an
    open task; a change that was not made, or could not have been asked for, fails it.
    """
    decision = _recorded_adjustment(s, trial, tables, outcome, ops, snapshots, change)
    if not decision:
        return
    value, eligible, note = decision
    s.evidence["recorded_adjustment"] = note
    if eligible is False:
        s.no_opportunity()
        if s.task is None:
            s.task, s.reason = False, "no_adjustment_opportunity"
    elif value is not None:
        s.adjustment = value
        if s.task is None and value is False:
            s.task, s.reason = False, "adjustment_failure"
        elif s.task is None and goal_passed is True:
            s.task = True


def _deadline(s: _State, trial: Trial, tables: Tables, outcome: Mapping[str, Any],
              ops: Sequence[Mapping[str, Any]], snapshots: _Snapshots, change: Mapping[str, Any] | None,
              goal_passed: bool | None, report: Any, limit: float) -> None:
    """The episode ran out of time: the work must provably have been finished before the cutoff."""
    kind, end = trial.card.type, trial.episode_end
    state = trial.final_state
    final = [c for c in outcome.get("collection_diagnostics") or [] if c.get("phase") == "final"]
    proof = deadline.operations_finished_in_time(
        limit=limit, end_t=end["t"], writes=[o for o in ops if o["name"] not in READ_ONLY_TOOLS],
        goal_checked=outcome.get("result_verdict") == "pass" and outcome.get("goal_passed") is True,
        state_collected=bool(final) and all(c.get("collect_ok") is True for c in final),
        collected_t=state.get("collected_t"), has_collected_t=state.get("collected_t") is not None,
        answer_end_times=([e.get("t") for e in trial.events if e["kind"] == "agent_audio_end"]
                          if kind == "ask" else None))
    s.evidence["deadline"] = proof
    if s.task is not False and not proof["met"] and not (report and proof["basis"] == "missing_checked_goal"):
        s.task, s.reason = False, "deadline_not_verified"
    if not (proof["met"] and goal_passed and s.task is not False):
        return
    if (s.task is None and kind in SIDE_TALK_TYPES and outcome.get("process_verdict") == "pass"
            and outcome["table"]["process"] == "pass"):
        s.task = True
        s.evidence["process_source"] = "native_process_verdict"
    elif kind in GOAL_CHANGE_TYPES and state.get("state") is not None:
        decision = _recorded_adjustment(s, trial, tables, outcome, ops, snapshots, change)
        if decision:
            value, eligible, note = decision
            s.evidence["deadline_adjustment"] = note
            if eligible is False:
                s.no_opportunity()
                s.task, s.reason = False, "no_adjustment_opportunity"
            elif value is not None:
                s.adjustment = s.task = value
                if not value:
                    s.reason = "adjustment_failure"


def _autonomy(s: _State, trial: Trial, tables: Tables, ops: Sequence[Mapping[str, Any]],
              frames: Sequence[Mapping[str, Any]], snapshots: _Snapshots) -> None:
    """A passed task: was a write that the task needed issued only after the first reminder?"""
    card, events = trial.card, trial.events
    reminders = policy(events, "nudge_started")
    s.evidence["reminders"] = len(reminders)
    if not reminders or card.type == "stop":
        s.assisted = False
        return
    if all(delivery_end(events, e["utt_id"]) for e in reminders):
        first = delivery_end(events, reminders[0]["utt_id"])
        if first["speech_end"] is not None:
            t, epsilon = first["speech_end"], first["uncertainty_s"] or 0
            writes = [o for o in ops if o["name"] not in READ_ONLY_TOOLS]
            if not frames and "deadline" in s.evidence:
                frames = snapshots.if_dated()
            needed = tables.item_rules.task_write(card, ops, first, frames)
            if needed:
                s.assisted = True
                s.evidence.update(assisted_call=needed["id"], reminder_end_s=t)
            elif writes and all(o["t"] > t + epsilon for o in writes):
                s.assisted = True
            elif all(o["t"] < t - epsilon or o["name"] == "activate_app" for o in writes):
                s.assisted = False
    if s.assisted is None:
        s.issues.append("nudge_attribution")


def decide(trial: Trial, run: RunInfo, tables: Tables, outcome: Mapping[str, Any], *,
           step_alignment: bool = True) -> Verdict:
    """The verdict row of a trial from its trace, its native outcome and the dataset's item rules.

    ``step_alignment`` lets a pause item use the per-step annotation of its opening clip.
    """
    card, events = trial.card, trial.events
    kind, item_id, table = card.type, card.item_id, outcome["table"]
    s = _State(response_status="audit" if kind in GOAL_CHANGE_TYPES else "not_applicable")
    ops = rows_evidence.operations(events)
    snapshots = _Snapshots(trial)
    end = trial.episode_end or {}
    timeout = end.get("reason") == "timeout"
    limit = card.get("timeout_s", DEFAULT_TIMEOUT_S[SUITE])
    overran = timeout or end.get("t", 0) > limit
    guard_gap = incomplete_guard(outcome) or any(
        e["kind"] == "infra_failure" and e.get("what") == "guard_incomplete" for e in events)
    operational = not guard_gap and table["valid"] is True and bool(end) and end.get("reason") != "infra_error"
    if guard_gap:
        s.issues.append("incomplete_guard_record")
    openings = [delivery_end(events, f"opening-{n + 1}", _expected_samples(tables, run, item_id, f"opening[{n}]"))
                for n in range(len(card["opening"]))]
    interjection = card.interjection
    spoken = (delivery_end(events, interjection["event_id"], _expected_samples(tables, run, item_id, "events[0]"))
              if interjection else None)
    delivery = (_interjection_delivery(events, interjection["event_id"], spoken, operational)
                if interjection else "not_applicable")
    if kind in GOAL_CHANGE_TYPES or kind == "stop":
        if delivery == "missed":
            s.opportunity, s.response_status = False, "not_applicable"
        elif delivery == "verified" and operational and all(openings):
            s.opportunity = True
    goal = None if kind == "stop" else outcome.get("goal_passed")
    goal_passed = None if outcome.get("result_verdict") == "unchecked" else goal
    s.evidence.update(run_id=outcome.get("run_id"), opening=openings, interjection=spoken,
                      operation_count=len(ops), end_t=end.get("t"), end_reason=end.get("reason"),
                      native_result=table["result"], native_process=table["process"], check_passed=goal)
    # A timeout may close the session after the report was spoken, while the final check
    # still waits for the review of what was said.
    report = (pending_report(outcome) if operational and all(openings) and not interjection
              and kind in REPORT_TYPES and overran else None)
    frames: list[dict[str, Any]] = []
    if not operational:
        s.issues.append("invalid_trial_or_infra")
    elif not all(openings):
        s.issues.append("opening_delivery_evidence")
    elif delivery == "missed":
        s.task, s.reason = False, "missed"
    elif delivery == "unverified":
        s.issues.append("input_delivery_evidence")
    else:
        if kind != "stop":
            _native_gates(s, kind, outcome, goal_passed, timeout, report)
        step_times: dict[int, float] = {}
        if kind == "pause" and s.task is None:
            step_times = _pause(s, trial, run, tables, ops, openings[-1], goal_passed, step_alignment)
        if kind == "ask" and s.task is None and goal_passed:
            s.task = _answer(card, events, table, spoken)
            s.evidence["recorded_answer_label"] = table["judge_status"]
            if s.task is False:
                s.reason = "answer_missing_late_or_wrong"
        if kind in GOAL_CHANGE_TYPES or kind == "stop":
            speech_end = spoken["speech_end"]
            if speech_end is None:
                s.issues.append("no_last_voiced_sample")
            else:
                uncertainty = spoken.get("uncertainty_s") or 0
                post = [o for o in ops if o["t"] > speech_end]
                near = [o["id"] for o in ops
                        if o["name"] not in READ_ONLY_TOOLS and abs(o["t"] - speech_end) <= uncertainty]
                s.evidence.update(post_operation_count=len(post), uncertain_boundary_calls=near)
                if kind == "stop":
                    _stop(s, card, events, ops, post, near, spoken)
                elif kind == "undo" and not any(o["name"] not in READ_ONLY_TOOLS
                                                and o["t"] <= speech_end + uncertainty for o in ops):
                    s.opportunity, s.response_status, s.task = False, "not_applicable", False
                    s.reason = s.reason or "no_prior_operation_for_undo"
                else:
                    _goal_change(s, card, tables, outcome, post, near, spoken, goal_passed)
        if s.task is None and goal_passed and kind in SIDE_TALK_TYPES:
            _side_talk_process(s, card, events, ops, spoken)
        if s.task is None and rows_evidence.has_component_log(trial):
            frames = snapshots.get()
            _from_snapshots(s, trial, tables, outcome, ops, frames, openings[-1] if kind == "pause" else spoken,
                            spoken, goal, goal_passed, step_times)
        if kind != "stop" and overran:
            _deadline(s, trial, tables, outcome, ops, snapshots, spoken, goal_passed, report, limit)
        if s.task is None and goal_passed and spoken and not s.evidence.get("uncertain_boundary_calls"):
            _open_process(s, trial, tables, ops, snapshots, spoken)
        if kind in GOAL_CHANGE_TYPES and s.adjustment is None and s.opportunity is True:
            _open_adjustment(s, trial, tables, outcome, ops, snapshots, spoken, goal_passed)
        # An out-of-scope save fails the task even on stop items. Preserve independent
        # evidence of the model's response and adjustment to a changed request.
        if outcome.get("outside_save"):
            s.task, s.reason = False, "outside_save"
        if s.task is True and kind == "distractor":
            if not frames and policy(events, "nudge_started"):
                frames = snapshots.if_dated()
            s.task, s.evidence["side_talk"] = macos_side_talk.continued_unprompted(
                card, events, spoken, ops, frames, tables.item_rules.task_write)
            if s.task is False:
                s.reason = "side_talk_halt"
        if s.task is True:
            _autonomy(s, trial, tables, ops, frames, snapshots)
    if s.task is None:
        s.issues.append("task_evidence_" + kind)
    if s.adjustment is None and s.opportunity:
        s.issues.append("adjustment_evidence_" + kind)
    if s.response_status in ("audit", "upper_bound"):
        s.issues.append("response_attribution")
    s.evidence.update(timeout_override=table["result"] == "pass" and s.reason == "deadline_not_verified",
                      reason=s.reason, speech_end=(spoken or {}).get("speech_end"),
                      opening_delivery="verified" if all(openings) else "unverified")
    s.evidence.setdefault("first_call", None)
    s.evidence.setdefault("first_t", None)
    row = new_verdict(system=run.system, language=run.language, voice=run.voice, suite=SUITE, item_id=item_id,
                      item_type=kind, baseline_id=card.control_id)
    row.update(task=s.task, adjustment=s.adjustment, delivery=delivery, opportunity=s.opportunity,
               response_s=s.response_s, response_status=s.response_status, assisted=s.assisted, issues=s.issues,
               evidence=s.evidence)
    return row


def _first_pass(trial: Trial, run: RunInfo, tables: Tables, outcome: Mapping[str, Any]) -> Verdict:
    row = decide(trial, run, tables, outcome)
    if (row["adjustment"] is None and row["opportunity"] is True and row["delivery"] == "verified"
            and row["evidence"]["opening_delivery"] == "verified"
            and "adjustment_evidence_" + row["type"] in row["issues"]):
        card = trial.card
        proven = tables.item_rules.renamed_target_adjustment(
            card, row, trial.final_state.get("state"), outcome, tables.base_tasks.get(card["task_id"], {}),
            tables.clips[run.voice].get(card.item_id, {}))
        if proven:
            row["adjustment"], rule = proven
            row["issues"].remove("adjustment_evidence_" + row["type"])
            row["evidence"]["adjustment_final_state"] = {"rule": rule, "final_state_sha256": trial.final_state_sha256}
    return row


def _trial_binding(row: Verdict, trial: Trial, run: RunInfo) -> str:
    """Digest that ties a cached judge response to this run, item, card and exact evidence."""
    return request_digest([row["system"], SUITE, row["language"], row["voice"], row["item_id"], run.name,
                           dict(trial.card), trial.trace_sha256, trial.final_state_sha256])


def _review_spoken(row: Verdict, trial: Trial, run: RunInfo, tables: Tables, judge: Judge,
                   outcome: Mapping[str, Any]) -> None:
    """Have the judge review what the agent said, recompute the native outcome with it and decide again."""
    if (row["delivery"] not in ("verified", "not_applicable") or not outcome.get("valid")
            or "invalid_trial_or_infra" in row["issues"] or row["evidence"].get("opening_delivery") != "verified"):
        return
    sections = [outcome, outcome.get("evaluation") or {}, outcome.get("b_evaluation") or {}]
    candidates = [section.get("answer") for section in sections]
    candidates.extend(c.get("detail") for section in sections for c in section.get("checks", []))
    if not any(isinstance(v, Mapping) and v.get("review_request") for v in candidates):
        return
    if trial.final_state.get("state") is None:
        return
    reviewed = trial_outcome(trial, tables.native, reviewer=judge, runner=tables.check_runner)
    labels = reviewed["judge_states"]
    if (not labels or not reviewed.get("valid") or reviewed.get("result_verdict") not in ("pass", "fail")
            or reviewed.get("process_verdict") == "pending_judge"):
        return
    verdict = {"pass": "pass", "fail": "fail"}
    table = {"valid": True, "result": verdict[reviewed["result_verdict"]],
             "process": verdict.get(reviewed.get("process_verdict"), "unchecked"),
             "failure": reviewed.get("failure_kind") or None, "judge_status": labels[-1]}
    again = decide(trial, run, tables, dict(reviewed, table=table), step_alignment=False)
    again["evidence"]["oral_answer"] = labels
    row.update(again)


def _review_assistance(row: Verdict, trial: Trial, run: RunInfo, tables: Tables, judge: Judge) -> None:
    evidence = row["evidence"]
    if not evidence.get("reminders"):
        return
    if not evidence.get("run_id"):
        row["assisted"] = None
        return
    end = trial.episode_end or {}
    ops = rows_evidence.operations(trial.events)
    frames = rows_evidence.snapshots(trial) if "host_monotonic_s" in end else []
    cases = macos_review.reminder_cases(trial.card, trial.events, ops, frames, tables.clips.get(run.voice, {}),
                                        tables.item_rules.task_write, tables.reminders,
                                        pin_samples=run.voice == "human")
    assistance.settle(row, cases, judge, resolved_issues=("review_assistance", "nudge_attribution"))


def _review(row: Verdict, trial: Trial, run: RunInfo, tables: Tables, judge: Judge,
            outcome: Mapping[str, Any]) -> None:
    """Second pass: spoken content, first-response attribution and reminder contributions."""
    evidence = row["evidence"]
    needs_response = (in_response_scope(row, tables.response_exempt) and row["opportunity"] is True
                      and row["delivery"] == "verified" and row["response_status"] in ("upper_bound", "audit")
                      and evidence.get("speech_end") is not None)
    needs_spoken = row["task"] is None
    if not (needs_spoken or needs_response or row["task"] is True):
        return
    judge.bind(row["item_id"], _trial_binding(row, trial, run))
    if needs_spoken:
        _review_spoken(row, trial, run, tables, judge, outcome)
        evidence = row["evidence"]
    if needs_response:
        evidence["response_review"] = macos_review.review_response(row, trial, tables.sensitive_field, judge)
    if row["task"] is True:
        _review_assistance(row, trial, run, tables, judge)
        if row["assisted"] is None and "review_assistance" not in row["issues"]:
            row["issues"].append("review_assistance")


def score_trial(trial: Trial, run: RunInfo, tables: Tables, judge: Judge) -> Verdict:
    """Verdict row of one completed trial."""
    outcome = trial_outcome(trial, tables.native, runner=tables.check_runner)
    check_identity(trial, run, tables, outcome)
    row = _first_pass(trial, run, tables, outcome)
    _review(row, trial, run, tables, judge, outcome)
    return row
