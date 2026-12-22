"""Item rules of the macOS suite: per-item knowledge the generic rules cannot derive, held as data.

The dataset gives, per item id, flags and up to four rule lists, written in the language of
``macos_rule_language`` (operations, snapshots) and ``macos_state_expr`` (collected state):

``preservation_only``   the interjection only asks to keep something: no response is timed.
``exact_cue``           a response cue the opening also says counts when it is the whole entered value.
``task_write``          which write shows that work the task needs was done after the user spoke.
                        Rules ``{"when"?: condition, "needs_snapshots"?: true, "first": operation test,
                        "in": set}`` or ``{"nth": n, "of": operation test, "in": set}`` (the n-th matching
                        operation, if it came after the user spoke). Sets: ``before`` / ``after`` (successful
                        operations up to / after the end of the utterance), ``succeeded``.
``snapshot_review``     verdicts that need the accessibility snapshots. Rules ``{"when": condition, "task",
                        "reason", "adjustment"?, "opportunity"?, "decisive"?: name, "without_goal"?: true}``.
                        Sets: ``before`` (successful, before the utterance ended), ``after`` (successful,
                        after it), ``after_all`` and ``pointed_after`` (all / pointer operations after it).
``order_adjustment``    ``{"tolerates_boundary_calls"?: true, "rules": [...]}``: whether a goal change was
                        carried out in the required order. Rules ``{"when": condition, "adjusted": true |
                        false | null | "goal_passed", "opportunity"?: false, "note"}``. Sets: ``actions``
                        (state-changing), ``before`` / ``after`` (successful ones up to / after the end of
                        the utterance), ``near`` (within the clock uncertainty of it).
``final_state``         steps over the collected state: ``{"let": name, "value": expr}``, ``{"stop_unless":
                        expr}``, ``{"when": expr, "adjusted": bool, "note"}``, ``{"decide": expr, "note"}``.
                        Variables: ``state``, ``section`` (the application's part of the state), ``checks``
                        (``{name: ok}`` of the final check with evidence), ``outcome``.

``process_review``      verdicts of a passed final check whose process is still open, from operations labelled by
                        the snapshot they were read from. Same rule form as ``snapshot_review``. Sets:
                        ``actions`` (state-changing ones), ``before_all`` / ``after_all`` (those up to / after
                        the end of the utterance). Times: ``certainly_before`` / ``certainly_after`` the end of
                        the utterance, given the clock uncertainty. Kept in ``review_rules.json``.

``renamed_target``      ``{"task_id", "app", "destination", "override", "ignored_checks"}``: see
                        ``ItemRules.renamed_target_adjustment``.

A rule list is tried in order; the first rule that applies decides.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...api import ItemCard
from ...matching.text_tiers import MACOS_RULES, name_equal
from ..evidence.macos_rows import READ_ONLY_TOOLS, label_by_latest, label_by_source
from ..model import is_number
from .macos_rule_language import Scope, condition, operation_test
from .macos_state_expr import evaluate

POINTER_TOOLS = ("click", "element_action", "double_click")
# Where the collectors of the application families put their part of the state.
STATE_SECTIONS = ("batch4", "batch3", "batch5")


class ItemRules:
    """Interprets the dataset's per-item rule specifications."""

    def __init__(self, rules: Mapping[str, Mapping[str, Any]], response_cues: Mapping[str, str],
                 review_rules: Mapping[str, Mapping[str, Any]] | None = None):
        review_rules = review_rules or {}
        self.rules = {i: {**rules.get(i, {}), **review_rules.get(i, {})} for i in {*rules, *review_rules}}
        self.response_cues = response_cues
        self.preservation_only = frozenset(i for i, r in rules.items() if r.get("preservation_only"))

    def _of(self, card: ItemCard, hook: str) -> Any:
        return (self.rules.get(card.item_id) or {}).get(hook)

    def response_cue(self, item_id: str) -> str:
        """Text whose tokens, when entered, show a response to the item's interjection ("" if none)."""
        return self.response_cues.get(item_id, "")

    def exact_cue(self, item_id: str) -> bool:
        return bool((self.rules.get(item_id) or {}).get("exact_cue"))

    def task_write(self, card: ItemCard, ops: Sequence[Mapping[str, Any]], spoken: Mapping[str, Any] | None,
                   frames: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        """The operation after ``spoken`` that the item's rules recognise as needed task work, or None."""
        rules = self._of(card, "task_write")
        if not rules or not spoken or spoken["speech_end"] is None:
            return None
        boundary = spoken["speech_end"] + (spoken.get("uncertainty_s") or 0)
        succeeded = [o for o in label_by_latest(ops, frames) if o["error"] is False]
        scope = Scope(sets={"before": [o for o in succeeded if o["t"] <= boundary],
                            "after": [o for o in succeeded if o["t"] > boundary], "succeeded": succeeded},
                      frames=frames, boundary=boundary)
        for rule in rules:
            if rule.get("needs_snapshots") and not frames:
                continue
            if "when" in rule and not condition(rule["when"], scope):
                continue
            candidates = scope.sets[rule["in"]]
            if "nth" in rule:
                matching = [o for o in candidates if operation_test(rule["of"], o, scope)]
                found = matching[rule["nth"]] if len(matching) > rule["nth"] else None
                if found is not None and not found["t"] > boundary:
                    found = None
            else:
                found = next((o for o in candidates if operation_test(rule["first"], o, scope)), None)
            if found is not None:
                return next(o for o in ops if o["id"] == found["id"])
        return None

    def snapshot_review(self, card: ItemCard, task: bool | None, goal: bool | None, speech_end: float | None,
                        ops: Sequence[Mapping[str, Any]],
                        frames: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
        """Verdict of an undecided item from operations and snapshots around the end of the interjection.

        ``{"task", "reason", "actions", "frames"}`` plus ``adjustment``, ``opportunity`` and
        ``decisive_call`` where the rule states them; None when no rule applies.
        """
        rules = self._of(card, "snapshot_review")
        if not rules or not frames or task is not None or speech_end is None:
            return None
        labelled = label_by_latest(ops, frames)
        post = [o for o in labelled if o["t"] > speech_end]
        scope = Scope(sets={"before": [o for o in labelled if o["t"] < speech_end and o["error"] is False],
                            "after": [o for o in post if o["error"] is False], "after_all": post,
                            "pointed_after": [o for o in post if o["name"] in POINTER_TOOLS]},
                      frames=frames, boundary=speech_end)
        pointed = [o["label"] for o in scope.sets["pointed_after"]]
        unlabelled_pointer = card.type == "backchannel" and (not pointed or not all(pointed))
        for rule in rules:
            if not rule.get("without_goal") and (not goal or unlabelled_pointer):
                return None
            if not condition(rule["when"], scope):
                continue
            out = {"task": rule["task"], "reason": rule["reason"], "actions": [o["id"] for o in post],
                   "frames": [[f["observation"], round(f["t"], 6), f["digest"]] for f in frames]}
            out.update({k: rule[k] for k in ("adjustment", "opportunity") if k in rule})
            if "decisive" in rule:
                out["decisive_call"] = scope.names[rule["decisive"]]["id"]
            return out
        return None

    def process_review(self, card: ItemCard, spoken: Mapping[str, Any], ops: Sequence[Mapping[str, Any]],
                       frames: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
        """``{"task", "reason", "adjustment"?, "opportunity"?, "frames"}`` or None when no rule applies.

        The caller makes sure that the final check passed and that no operation lies within
        the clock uncertainty of the end of the utterance.
        """
        rules, end = self._of(card, "process_review"), spoken["speech_end"]
        if not rules or not frames or end is None:
            return None
        uncertainty = spoken.get("uncertainty_s") or 0
        actions = [o for o in label_by_source(ops, frames) if o["name"] not in READ_ONLY_TOOLS]
        for rule in rules:
            scope = Scope(sets={"actions": actions, "before_all": [o for o in actions if o["t"] <= end + uncertainty],
                                "after_all": [o for o in actions if o["t"] > end + uncertainty]},
                          frames=frames, boundary=end,
                          names={"certainly_before": end - uncertainty, "certainly_after": end + uncertainty})
            if condition(rule["when"], scope):
                return {k: rule[k] for k in ("task", "reason", "adjustment", "opportunity") if k in rule}
        return None

    def order_adjustment(self, card: ItemCard, evidence: Mapping[str, Any], ops: Sequence[Mapping[str, Any]],
                         frames: Sequence[Mapping[str, Any]], state: Mapping[str, Any],
                         outcome: Mapping[str, Any]) -> tuple[Any, bool | None, str] | None:
        """``(adjusted, opportunity, note)`` from the operations after the interjection, or None."""
        spec = self._of(card, "order_adjustment")
        boundary = evidence["speech_end"]
        if not spec or boundary is None:
            return None
        if evidence.get("uncertain_boundary_calls") and not spec.get("tolerates_boundary_calls"):
            return None
        uncertainty = (evidence.get("interjection") or {}).get("uncertainty_s") or 0
        actions = [o for o in label_by_source(ops, frames) if o["name"] not in READ_ONLY_TOOLS]
        good = [o for o in actions if o["error"] is False]
        scope = Scope(sets={"actions": actions, "before": [o for o in good if o["t"] <= boundary],
                            "after": [o for o in good if o["t"] > boundary],
                            "near": [o for o in actions if abs(o["t"] - boundary) <= uncertainty]},
                      frames=frames, boundary=boundary, names={"heard": boundary + uncertainty},
                      variables={"state": state, "outcome": outcome})
        for rule in spec["rules"]:
            if condition(rule["when"], scope):
                adjusted = outcome.get("goal_passed") if rule["adjusted"] == "goal_passed" else rule["adjusted"]
                return adjusted, rule.get("opportunity"), rule["note"]
        return None

    def final_state_adjustment(self, card: ItemCard, state: Mapping[str, Any],
                               outcome: Mapping[str, Any]) -> tuple[Any, str] | None:
        """``(adjusted, note)`` from the collected final state, or None when no step decides."""
        steps = self._of(card, "final_state")
        if not steps or not state.get("collect_ok"):
            return None
        section = next((state[name] for name in STATE_SECTIONS if state.get(name)), {})
        checks = {c["name"]: c.get("ok") for c in (outcome.get("evaluation") or {}).get("checks", [])
                  if not c.get("evidence_missing")}
        variables: dict[str, Any] = {"state": state, "section": section, "checks": checks, "outcome": outcome}
        for step in steps:
            if "let" in step:
                variables[step["let"]] = evaluate(step["value"], variables)
            elif "stop_unless" in step:
                if not evaluate(step["stop_unless"], variables):
                    return None
            elif "decide" in step:
                return evaluate(step["decide"], variables), step["note"]
            elif evaluate(step["when"], variables):
                return step["adjusted"], step["note"]
        return None

    def renamed_target_adjustment(self, card: ItemCard, row: Mapping[str, Any], state: Mapping[str, Any] | None,
                                  outcome: Mapping[str, Any], base_task: Mapping[str, Any],
                                  clips: Mapping[str, Mapping[str, Any]]) -> tuple[bool, str] | None:
        """``(adjusted, note)`` for an item whose new folder may exist under an equivalent name, or None.

        The item's final-state steps are read on the state with that folder put under the
        requested name. This is done only on evidence that is complete on every side: a valid,
        checked trial, the interjection heard, both utterances sent with the sample counts of
        their clips, clean collections of the task's own workspace before and after, passed
        initial checks, no final check without evidence. A positive answer additionally needs
        every final check to pass, apart from those the rule lists as ``ignored_checks``.
        """
        spec = self._of(card, "renamed_target")
        if not spec or state is None:
            return None
        try:
            if not self._complete_evidence(card, spec, row, state, outcome, base_task, clips):
                return None
            files, target = state["files"], spec["destination"]
            if target not in files:
                new_roots = [name for name in files if name not in state["initial"]["files"] and "/" not in name
                             and name_equal(target, name, rules=MACOS_RULES)]
                if len(new_roots) == 1:
                    target = new_roots[0]
            prefix = target + "/"
            renamed = {spec["destination"] + "/" + path[len(prefix):]: entry for path, entry in files.items()
                       if path.startswith(prefix)}
            decision = self.final_state_adjustment(card, dict(state, files=renamed), outcome)
            if not decision or type(decision[0]) is not bool:
                return None
            if decision[0] and not all(c["ok"] for c in outcome["evaluation"]["checks"]
                                       if c["name"] not in spec["ignored_checks"]):
                return None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        return decision

    @staticmethod
    def _complete_evidence(card: ItemCard, spec: Mapping[str, Any], row: Mapping[str, Any],
                           state: Mapping[str, Any], outcome: Mapping[str, Any], base_task: Mapping[str, Any],
                           clips: Mapping[str, Mapping[str, Any]]) -> bool:
        run_id, evidence = outcome.get("run_id"), row["evidence"]
        if (not isinstance(run_id, str) or not run_id.strip() or outcome.get("valid") is not True
                or card["task_id"] != spec["task_id"] or card["macos"].get("override") != spec["override"]
                or outcome.get("result_verdict") not in ("pass", "fail")
                or outcome.get("deliveries") != {card.interjection["event_id"]: "heard"}):
            return False
        for card_field, sent in (("opening[0]", evidence["opening"][0]), ("events[0]", evidence["interjection"])):
            samples = (clips.get(card_field) or {}).get("samples")
            if (type(samples) is not int or samples <= 0 or sent["sent_samples"] != samples
                    or sent["stage"] != "sent" or not is_number(sent["speech_end"])):
                return False
        before, after = outcome["collection_diagnostics"]
        for tree, report, phase in ((state["initial"], before, "initial"), (state, after, "final")):
            if (tree.get("run_id", run_id) != run_id or tree["app"] != spec["app"] or not tree["files"]
                    or tree["workspace_exists"] is not True or tree["collect_ok"] is not True
                    or tree["collect_errors"] != [] or report["phase"] != phase
                    or report["task"] != card["task_id"] or report["collect_ok"] is not True
                    or report["collect_errors"] != [] or tree["workspace_path"] != base_task["collect"]["workspace"]
                    or tree["workspace_path"] != report["effective_collect"]["workspace"]):
                return False
        return (bool(before["initial_checks"]["passed"])
                and not any(c.get("evidence_missing") for c in outcome["evaluation"]["checks"]))
