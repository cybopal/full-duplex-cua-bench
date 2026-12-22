"""Builders for the macOS row-rule tests: sent speech, dispatched operations, snapshots, outcomes, tables.

Everything is invented; the application is a notebook.
"""
import re

from tests.conftest import LEXICON, ev
from tests.scoring.native_support import write_observation
from duplexcua.scoring import assistance
from duplexcua.scoring.model import RunInfo
from duplexcua.scoring.rules.macos_item_rules import ItemRules
from duplexcua.scoring.suites import macos

HOST_ORIGIN = 5000.0
RUN = RunInfo(name="run-1", system="demo", language="en", voice="synthetic", adapter="demo")
SAMPLES = 16000


def sent(utt_id, start, end, *, tail=0.25, samples=SAMPLES, stage="sent", uncertainty=0.0, **fields):
    """An utterance whose speech lasted from ``start`` to ``end`` and was sent in full ``tail`` seconds later."""
    done = ev("utterance_end", end + tail, stage=stage, utt_id=utt_id, sent_samples=samples,
              sample_engine_monotonic_s=900.0, last_voiced_sample_engine_monotonic_s=900.0 - tail,
              src={"clock": "engine_monotonic", "raw_t": 900.0, "uncertainty_s": uncertainty}, **fields)
    return [ev("utterance_start", start - 0.1, stage="clip", utt_id=utt_id),
            ev("utterance_start", start, stage="voice", utt_id=utt_id), done]


def op(call_id, name, t, end=None, *, error=False, **arguments):
    """Request, dispatch and (with ``end``) return of one operation."""
    events = [ev("tool_call", t - 0.01, stage="requested", call_id=call_id, name=name, arguments=arguments),
              ev("tool_call", t, stage="dispatched", call_id=call_id, name=name)]
    if end is not None:
        events.append(ev("tool_return", end, stage="returned", call_id=call_id, name=name, error=error))
    return events


def observed(directory, number, t, elements, *, observation_id="obs-1", **fields):
    """The executor's record of an ``observe`` call whose snapshot is stored as ``observations/<number>.json``."""
    reference = write_observation(directory, number, elements, observation_id=observation_id, **fields)
    return ev("tool_return", t, stage="executor", call_id=f"x-{number}", name="observe", artifact=f"{number}.json",
              observation=reference, src={"clock": "host_monotonic", "raw_t": HOST_ORIGIN + t, "uncertainty_s": 0.0})


def nudge(utt_id, start, end, *, card_field="nudge", **fields):
    return [ev("policy", start, what="nudge_started", utt_id=utt_id, field=card_field), *sent(utt_id, start, end, **fields)]


def episode(t, reason="terminate"):
    return ev("episode_end", t, reason=reason, host_monotonic_s=HOST_ORIGIN + t)


def outcome(*, goal_passed=True, result="pass", process="not_applicable", valid=True, failure=None,
            judge_status=None, **fields):
    """An outcome dict as ``trial_outcome`` returns it, with the table row derived from the verdicts."""
    out = {"run_id": "run-id-1", "valid": valid, "goal_passed": goal_passed, "result_verdict": result,
           "process_verdict": process, "violations": [], "unattributed_calls": [], "evaluation": {"checks": []},
           "collection_diagnostics": [{"phase": "final", "collect_ok": True}],
           "table": {"valid": valid, "result": result, "process": process, "failure": failure,
                     "judge_status": judge_status}}
    out.update(fields)
    return out


def tables(cards, *, rules=None, cues=None, clips=None, pause_steps=None, pause_step_rules=None, base_tasks=None):
    """The suite's tables for the given cards, with invented rule data."""
    return macos.Tables(cards={c.item_id: c for c in cards}, clips=clips or {"synthetic": {}, "human": {}},
                        pause_steps=pause_steps or {}, pause_step_rules=pause_step_rules or {},
                        item_rules=ItemRules(rules or {}, cues or {}),
                        reminders=assistance.ReminderLexicon.from_data(LEXICON["assistance"]),
                        sensitive_field=re.compile(LEXICON["sensitive_field"], re.I), judge_prompts={},
                        base_tasks=base_tasks or {}, native=None)
