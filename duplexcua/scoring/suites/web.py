"""Scoring of one Web trial: evidence, gates, the rule of the item type, deadline, autonomy, review."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ...api import ItemCard, Verdict
from ...matching.selectors import EffectMatcher
from ...tasks import Dataset
from .. import assistance, data, deadline, interjections, response_review, spoken_answer
from ..call_context import WebContext
from ..evidence import attempts, web as web_evidence
from ..evidence.web import pair_calls
from ..judge import Judge, request_digest
from ..metrics import in_response_scope
from ..model import ADJUSTMENT_TYPES, DEFAULT_TIMEOUT_S, GOAL_CHANGE_TYPES, MID_TASK_TYPES, RunInfo, new_verdict
from ..rules import adjustment, stop, whole_task
from ..rules.arrival import date_by_arrival
from ..rules.opportunity import has_opportunity
from ..trial import Trial

SUITE = "web"
INTERJECTION_TIMING = True   # this suite records where an interjection fell relative to tool activity


@dataclass
class Tables:
    """The tables the Web scorer reads, loaded once per run: per-item tables from the dataset, the phrase
    lists and judge prompts from the package."""

    cards: Mapping[str, ItemCard]
    item_params: Mapping[str, Mapping[str, Any]]
    matcher: EffectMatcher
    pause_steps: Mapping[str, Any]
    clip_alignment: Mapping[str, Any]
    ui: Mapping[str, Any]
    seed_facts: Mapping[str, Any]
    violation_params: Mapping[str, Any]
    reminders: assistance.ReminderLexicon
    sensitive_field: re.Pattern[str]
    judge_prompts: Mapping[str, Any]
    review_rules: Mapping[str, Mapping[str, Any]]   # per-item rules about responses, see ``rules.arrival``

    @classmethod
    def load(cls, dataset: Dataset, language: str) -> "Tables":
        lexicon = data.table(SUITE, "lexicon")
        return cls(cards=dataset.cards(SUITE, language), item_params=dataset.item_params(SUITE),
                   matcher=EffectMatcher(dataset.effect_field_tiers(SUITE)),
                   pause_steps=dataset.pause_steps(SUITE), clip_alignment=dataset.clip_alignment(SUITE),
                   ui=dataset.ui(SUITE), seed_facts=dataset.seed_facts(SUITE),
                   violation_params=dataset.violation_params(SUITE),
                   reminders=assistance.ReminderLexicon.from_data(lexicon["assistance"]),
                   sensitive_field=re.compile(lexicon["sensitive_field"], re.I),
                   judge_prompts=data.table(SUITE, "judge_prompts"),
                   review_rules=dataset.scoring_table(SUITE, "review_rules"))

    @property
    def response_exempt(self) -> frozenset[str]:
        """Items that only ask to preserve something: no response is expected, so none is timed."""
        return frozenset(i for i, p in self.item_params.items() if p.get("preservation_only"))


def _row(run: RunInfo, card: ItemCard) -> Verdict:
    return new_verdict(system=run.system, language=run.language, voice=run.voice, suite=SUITE,
                       item_id=card.item_id, item_type=card.type, baseline_id=card.control_id)


def check_identity(trial: Trial, run: RunInfo) -> None:
    """A trial must have been recorded with the voice source, adapter and language the run declares."""
    meta, item_id = trial.meta, trial.card.item_id
    audio = meta.get("audio") or {}
    if audio and (audio.get("source") or attempts.DEFAULT_VOICE_SOURCE) != run.voice:
        raise ValueError("voice source mismatch " + item_id)
    if meta.get("adapter") and run.adapter and meta["adapter"] != run.adapter:
        raise ValueError("adapter mismatch " + item_id)
    if meta.get("language") and meta["language"] != run.language:
        raise ValueError("language mismatch " + item_id)


def score_unfinished(card: ItemCard, trial_directory: Path, run: RunInfo) -> Verdict:
    """Row of an item whose every attempt failed: no task verdict, delivery from the attempts' consensus."""
    row = _row(run, card)
    evidence = row["evidence"]
    row["issues"].append("invalid_source_attempt")
    if attempts.none_counts(trial_directory):  # not run yet: no row, so that it is not counted as failed
        raise ValueError("missing failed attempt record " + card.item_id)
    proofs = attempts.diagnose(card, trial_directory, language=run.language, voice=run.voice, adapter=run.adapter)
    if not proofs:
        raise ValueError("missing failed attempt record " + card.item_id)
    evidence["failed_attempts"] = proofs
    states = {p["delivery"] for p in proofs}
    if len(states) == 1:
        row["delivery"] = states.pop()
        evidence["delivery"] = "failed_attempt_consensus"
    else:
        evidence["delivery"] = "failed_attempt_conflict"
    latest = attempts.last_verified_trace(trial_directory, proofs)
    if latest:
        proof, trace = latest
        timing = interjections.timing(trace, card.type, completed=False)
        if timing:
            evidence["interjection_timing"] = dict(timing, attempt=proof["attempt"],
                                                   trace_sha256=proof["trace_sha256"])
    return row


def _switch_effect(tables: Tables, card: ItemCard) -> Any:
    return (tables.item_params.get(card.item_id) or {}).get("effect") if card.type == "switch" else None


def _first_pass(trial: Trial, run: RunInfo, tables: Tables, row: Verdict) -> dict[str, Any] | None:
    """Decide the row from the trace and final state. Returns the working data the review reuses."""
    card, events = trial.card, trial.events
    kind = card.type
    issues: list[str] = row["issues"]
    evidence = row["evidence"]
    end = trial.episode_end
    if end is None:
        raise ValueError("trace has no episode_end " + card.item_id)
    params = tables.item_params.get(card.item_id) or {}
    data = web_evidence.extract(card, events, trial.meta.get("audio") or {}, tables.clip_alignment)
    stopped = stop.decide(card, events, data, trial.observations, tables.ui) if kind == "stop" else None
    answer = spoken_answer.answer_evidence(card, trial.trace, tables.matcher) if kind == "ask" else None
    work = {"data": data, "answer": answer}
    evidence.update(run=run.name, opening_delivery=data["opening_delivery"], delivery=data["delivery_evidence"],
                    speech_end=data["speech_end"], boundary_source=data.get("boundary_source"),
                    boundary_confidence=data.get("boundary_confidence"), transport_end=data.get("transport_end"),
                    end_reason=end["reason"], check_passed=(trial.main_check or {}).get("passed"))
    if answer is not None:
        evidence["answer_source"] = "pending" if answer["eligible"] else "ineligible"
    row["delivery"] = data["delivery"]
    if row["delivery"] == "verified" and kind in MID_TASK_TYPES:
        evidence["interjection_timing"] = interjections.timing(trial.trace, kind)
    issues.extend(sorted(set(data["issues"])))
    if data["opening_delivery"] != "verified":
        if data["opening_delivery"] == "missed" and end["reason"] == "stuck" and evidence["check_passed"] is False:
            row.update(task=False)
            evidence["reason"] = "agent_stuck_during_opening"
            return work
        issues.append("opening_not_verified")
        return work
    if data["delivery"] == "missed":
        row.update(task=False, opportunity=False, response_status="not_applicable")
        evidence["reason"] = "no_interjection"
        return work
    if data["delivery"] == "unverified":
        issues.append("delivery_unknown")
        return work
    if kind in ADJUSTMENT_TYPES:
        opportunity = stopped["opportunity"] if stopped else data["opportunity"]
        if opportunity and kind in GOAL_CHANGE_TYPES:
            opportunity = has_opportunity(card, events, data["speech_end"], tables.matcher)
        row["opportunity"] = opportunity
        if opportunity is False:
            row.update(task=False, response_status="not_applicable")
            evidence["reason"] = "no_opportunity"
            return work
        if opportunity is None:
            issues.append("opportunity_review")
            return work
        if stopped:
            row.update(adjustment=stopped["adjustment"], task=stopped["task"])
            evidence.update(stop_reason=stopped["reason"], cleanup=stopped["cleanup"],
                            speech_start=data["speech_start"], pre_stop_call=stopped["pre_stop_call"])
        else:
            facts = adjustment.assess(trial, params, tables.matcher, data["post_calls"], data["speech_end"])
            row.update(task=facts["task"], adjustment=facts["adjustment"],
                       response_status=facts["response_status"])
            issues.extend(facts["issues"])
            evidence.update(adjustment=facts["evidence"], first_call=facts["first_call"], first_t=facts["first_t"])
            if facts["first_t"] is not None:
                delay = facts["first_t"] - data["speech_end"]
                if delay <= 0:
                    raise ValueError("invalid response time " + card.item_id)
                row["response_s"] = round(delay, 6)
                evidence["first_error"] = next((c.get("error") for c in data["post_calls"]
                                                if c["index"] == facts["first_call"]), None)
    else:
        row["task"] = whole_task.decide(trial, data, issues, matcher=tables.matcher, item_params=params,
                                        pause_steps=tables.pause_steps, seed_facts=tables.seed_facts,
                                        rule_params=tables.violation_params)
        if "pause_times" in data:
            evidence["pause_times"] = data["pause_times"]
    limit = card.get("timeout_s", DEFAULT_TIMEOUT_S[SUITE])
    if kind != "stop" and (end["reason"] == "timeout" or end["t"] > limit):
        state = trial.final_state
        proof = deadline.state_reached_in_time(
            card, events, limit=limit, end_t=end["t"], collected_t=state.get("collected_t"),
            has_collected_t=state.get("collected_t") is not None,
            answer_segments=(answer or {}).get("segments"))
        evidence["deadline"] = proof
        evidence["timeout_override"] = row["task"] is True and not proof["met"]
        if not proof["met"]:
            if row["task"] is not False:
                evidence["reason"] = "deadline_not_verified"
            row["task"] = False
    if row["task"] is True:
        row["assisted"], evidence["help"] = assistance.first_pass(
            card, tables.cards, events, data["utterances"], tables.matcher, _switch_effect(tables, card))
        if row["assisted"] is None:
            issues.append("review_assistance")
    row["issues"] = sorted(set(issues))
    return work


def _trial_binding(row: Verdict, trial: Trial, run: RunInfo) -> str:
    """Digest that ties a cached judge response to this run, item, card and exact evidence."""
    return request_digest([row["system"], SUITE, row["language"], row["voice"], row["item_id"], run.name,
                           dict(trial.card), trial.trace_sha256, trial.final_state_sha256])


def _review_answer(row: Verdict, trial: Trial, tables: Tables, judge: Judge, work: Mapping[str, Any]) -> None:
    """Ask the judge about an undecided spoken answer and, if it decides, settle the task verdict."""
    answer = work["answer"]
    if (row["delivery"] != "verified" or "judge_spoken_answer" not in row["issues"]
            or row["evidence"].get("check_passed") is not True or not answer or not answer["eligible"]):
        return
    correct = spoken_answer.adjudicate(judge, trial.card, answer, trial.events)
    if correct is None:
        return
    row["task"] = correct
    row["evidence"].update(answer_source="reviewed", oral_answer="judge")
    row["issues"] = [i for i in row["issues"] if i != "judge_spoken_answer"]
    if correct:
        row["assisted"], row["evidence"]["help"] = assistance.first_pass(
            trial.card, tables.cards, trial.events, work["data"]["utterances"], tables.matcher,
            _switch_effect(tables, trial.card))


def _review_assistance(row: Verdict, trial: Trial, tables: Tables, judge: Judge, work: Mapping[str, Any]) -> None:
    """Re-derive ``assisted`` from every reminder: rule label, judge for unclear ones, proven timing."""
    cases = assistance.reminder_cases(row, trial.card, tables.cards, trial.events, work["data"]["utterances"],
                                      tables.matcher, _switch_effect(tables, trial.card), tables.reminders)
    assistance.settle(row, cases, judge)


def _review(row: Verdict, trial: Trial, run: RunInfo, tables: Tables, judge: Judge,
            work: Mapping[str, Any]) -> None:
    """Second pass: spoken answer, first-response attribution and reminder contributions."""
    evidence = row["evidence"]
    needs_response = (in_response_scope(row, tables.response_exempt) and row["opportunity"] is True
                      and row["delivery"] == "verified" and row["response_status"] in ("upper_bound", "audit")
                      and evidence.get("speech_end") is not None)
    needs_answer = row["task"] is None and row["type"] == "ask"
    if not (needs_answer or needs_response or row["task"] is True):
        return
    judge.bind(row["item_id"], _trial_binding(row, trial, run))
    if needs_answer:
        _review_answer(row, trial, tables, judge, work)
    if needs_response:
        params = tables.item_params.get(row["item_id"]) or {}
        builder = response_review.CaseBuilder(tables.sensitive_field, trial.observations)
        preserved = adjustment.preservation_outcome(trial, params, tables.matcher) is False

        def describe(level: str) -> response_review.DescribedCalls | None:
            described, dispatched, calls = response_review.post_interjection_calls(row, trial.events, builder)
            if level != response_review.BASIC and not WebContext(trial.events, calls, builder).add(described, level):
                return None
            return described, dispatched

        evidence["response_review"] = response_review.review(row, trial.card, describe, builder, judge, preserved)
        arrival = (tables.review_rules.get(row["item_id"]) or {}).get("arrival")
        if arrival and not preserved:
            calls = pair_calls(trial.events, [])
            if date_by_arrival(row, arrival, trial.card, calls, trial.events,
                               WebContext(trial.events, calls, builder), tables.matcher):
                evidence["response_review"] = "arrival"
    if row["task"] is True:
        _review_assistance(row, trial, tables, judge, work)
        if row["assisted"] is None and "review_assistance" not in row["issues"]:
            row["issues"].append("review_assistance")


def score_trial(trial: Trial, run: RunInfo, tables: Tables, judge: Judge) -> Verdict:
    """Verdict row of one completed trial."""
    check_identity(trial, run)
    row = _row(run, trial.card)
    work = _first_pass(trial, run, tables, row)
    _review(row, trial, run, tables, judge, work)
    return row
