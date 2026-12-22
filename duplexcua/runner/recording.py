"""Tool trace and trial evidence policies selected before the environment starts."""
from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

from duplexcua.agents.prompts import FINISH_TOOL_NAME
from duplexcua.api import ActionOutcome, ActionStart, ToolResult, text_block

from .annotate import annotate

if TYPE_CHECKING:
    from .trial import _Trial, TrialResult


class DirectRecords:
    """Write an action pair at execution and annotate the timeline after closing."""

    record_setup_failure = False

    def request(self, trial: _Trial, call):
        return None

    def started(self, trial: _Trial, action: ActionStart) -> None:
        issued = trial._current
        trial.trace.log("tool_call", seq=issued.seq, name=action.name, action=action.action,
                       arguments=action.arguments, state_changing=action.state_changing,
                       call_id=issued.call.call_id, response_id=issued.call.response_id)

    def finished(self, trial: _Trial, outcome: ActionOutcome) -> bool:
        issued = trial._current
        common = {"seq": issued.seq, "name": outcome.name, "action": outcome.action,
                  "state_changing": outcome.state_changing, "call_id": issued.call.call_id}
        trial.triggers.on_operation(issued.call.call_id, outcome.name, outcome.arguments, issued.call.response_id)
        if not outcome.ok:
            trial.trace.log("tool_return", **common, error=outcome.error)
            return trial.term.on_action(outcome, issued.seq)
        trial.n_actions = outcome.n_actions
        trial.trace.log("tool_return", **common, n_actions=outcome.n_actions, url=outcome.url,
                       screenshot=outcome.screenshot, dialog_open=outcome.dialog_open,
                       **({"locator": outcome.locator} if outcome.locator else {}))
        trial.triggers.on_tool_return(outcome.n_actions)
        return trial.term.on_action(outcome, issued.seq)

    def finish(self, trial: _Trial, call, seq, arguments) -> None:
        trial.trace.log("tool_call", seq=seq, name="terminate", action=FINISH_TOOL_NAME, arguments=arguments,
                       state_changing=False, call_id=call.call_id, response_id=call.response_id)
        trial.trace.log("tool_return", seq=seq, name="terminate", action=FINISH_TOOL_NAME,
                       state_changing=False, call_id=call.call_id)

    def reply(self, text: str) -> str:
        return text

    def note(self, execution):
        return None

    def delivered(self, trial: _Trial, issued) -> None:
        pass

    def end(self, trial: _Trial, result: TrialResult) -> dict:
        return {}

    def finalize(self, trial: _Trial, result: TrialResult, failures: list[str]) -> dict:
        trial.trace.rewrite(annotate(trial.trace.events, trial.link.info))
        return {}


class StagedRecords:
    """Keep every execution stage and the model's delivery evidence for offline scoring."""

    record_setup_failure = True

    def request(self, trial: _Trial, call):
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            arguments = {"raw": call.arguments}
        trial.trace.log("tool_call", stage="requested", name=call.name, call_id=call.call_id,
                       arguments=arguments, response_id=call.response_id)
        if call.name == FINISH_TOOL_NAME and arguments != {}:
            error = "finish_task takes no arguments"
            trial.trace.log("tool_return", stage="rejected", name=call.name, call_id=call.call_id,
                           error=True, reason=error)
            result = {"isError": True, "content": [{"type": "text", "text": error}]}
            return ToolResult(call.call_id, (text_block(json.dumps(result)),), True), None, True

    def started(self, trial: _Trial, action: ActionStart) -> None:
        issued = trial._current
        trial.trace.log("tool_call", stage="issued", issued_as="action" if action.state_changing else "tool",
                       name=action.name, call_id=issued.call.call_id, response_id=issued.call.response_id)
        if action.state_changing and not trial.sim.opened:
            trial.trace.log("policy", what="premature_action", name=action.name, call_id=issued.call.call_id)

    def finished(self, trial: _Trial, outcome: ActionOutcome) -> bool:
        trial.n_actions = outcome.n_actions
        return trial.term.on_action(outcome, trial._current.seq)

    def finish(self, trial: _Trial, call, seq, arguments) -> None:
        pass  # already recorded at request time

    def reply(self, text: str) -> str:
        return json.dumps({"content": [{"type": "text", "text": text}]}, ensure_ascii=False)

    def note(self, execution):
        if execution.notes:
            note, = execution.notes
            return note
        return None

    def delivered(self, trial: _Trial, issued) -> None:
        if trial._delivery_note is not None:
            note, call = trial._delivery_note, issued.call
            trial.trace.log("tool_return", stage="delivered", name=call.name, call_id=call.call_id,
                           evidence=note["evidence"], delivery="session_tool_result_returned")
            if note["state_changing"]:
                trial.trace.log("tool_return", stage="ended", name=call.name, call_id=call.call_id)
            if call.name != "say":
                trial.triggers.on_operation(call.call_id, call.name, note["arguments"], call.response_id)

    @staticmethod
    def _failure(result: TrialResult) -> str | None:
        if result.outcome != "completed":
            return "infra_error"
        return {"timeout": "model_timeout", "policy_invalid": "policy_invalid",
                "observation_unreadable": "observation_unreadable"}.get(result.reason, result.kind)

    def end(self, trial: _Trial, result: TrialResult) -> dict:
        return {"host_monotonic_s": trial.clock.t0 + trial.clock.now(), "failure_kind": self._failure(result)}

    def finalize(self, trial: _Trial, result: TrialResult, failures: list[str]) -> dict:
        end = next(e for e in trial.trace.events if e["kind"] == "episode_end")
        if result.stage != "setup":
            end["failure_kind"] = self._failure(result)
        if failures:
            end.update(errors=failures, infrastructure_errors=failures)
        if failures or result.stage == "close":
            trial.trace.rewrite(trial.trace.events)
        return {"run_id": uuid.uuid4().hex, "model_started": result.stage != "setup",
                "score_input": {"valid": result.outcome == "completed", "failure_kind": end["failure_kind"]},
                "deliveries": dict(trial.sim.deliveries) if trial.sim is not None else {}}


def recording_policy(name: str) -> DirectRecords | StagedRecords:
    """Select how to report actions, completion and the trial outcome."""
    try:
        return {"direct": DirectRecords, "staged": StagedRecords}[name]()
    except KeyError:
        raise ValueError(f"unknown tool recording policy {name!r}") from None
