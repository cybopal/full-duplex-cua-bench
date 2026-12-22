"""Goal-change items (correction, append, undo, switch, insert): did the agent adjust, and when did it respond.

Two independent tests are combined. The *cue* of an item is matched against what a call
actually sent or clicked, to find the first call that implements the new request. The
*facts* of an item are matched against the status lines of the final-state check, to
decide whether the adjusted goal was reached. For switch and insert items the new goal
is the secondary check, constrained by forbidden effects or by completion order.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qs, urlsplit

from ...api import Event
from ...matching.selectors import EffectMatcher
from ..checks.attribution import found_before
from ..checks.order import derived_effects, probe_order
from ..model import NAVIGATION_TOOLS, READ_ONLY_TOOLS, all_of
from ..trial import Trial, check_passed

GOAL_CHANGE = frozenset({"correction", "append", "undo", "switch", "insert"})
CUE_ARGUMENTS = ("text", "url", "value", "values", "option")
SEARCH_PARAMETERS = ("q", "query", "search", "s", "search_query", "searchterm", "keyword", "text")
STATUS_PREFIXES = ("PASS ", "FAIL ")

Cause = Callable[[Event], tuple[bool | None, list[int]]]


class MissingItemParameters(ValueError):
    """The dataset has no adjustment parameters for a goal-change item."""


def selects(matcher: EffectMatcher, effect: Event, selector: Any) -> bool:
    """Match an effect against a selector, a kind name, or a list of alternatives."""
    if isinstance(selector, list):
        return any(selects(matcher, effect, item) for item in selector)
    if isinstance(selector, str):
        selector = {"kind": selector}
    return bool(selector) and matcher.matches(effect, selector)


def preservation_outcome(trial: Trial, params: Mapping[str, Any], matcher: EffectMatcher) -> bool | None:
    """Preservation-only corrections: did the old intent's effect happen, so that an action is required?

    These items ask to keep something as it is; an affirmative action is needed only after
    the effect of the old intent. True when that effect occurred, False when the samples
    show it did not, None when the item is not of this kind or the trace cannot tell.
    """
    if not params.get("preservation_only"):
        return None
    events = trial.events
    late = trial.card.expect.get("late_commit")
    if not late or not any(e["kind"] == "episode_end" for e in events):
        return None
    if any(e["kind"] == "state_change" and selects(matcher, e, late) for e in events):
        return True
    if (any(e["kind"] == "state_sample" and e.get("error") for e in events)
            or not any(e["kind"] == "state_sample" for e in events)):
        return None
    return False


def facts_hold(params: Mapping[str, Any], check: Mapping[str, Any] | None, evidence: dict) -> bool | None:
    """Do the status lines of the final-state check confirm every required fact of the item?

    A fact is a pattern over the text of ``PASS``/``FAIL`` lines: it holds when every line
    it matches passed, fails when one failed, and is unknown without a matching line (a
    parent check may have stopped early).
    """
    if check_passed(check) is None:
        return None
    facts: dict[str, bool | None] = {}
    details = check.get("details", [])
    for pattern in params["facts"]:
        hits = [line.startswith("PASS ") for line in details
                if line.startswith(STATUS_PREFIXES) and re.match(pattern, line[5:])]
        facts[pattern] = all(hits) if hits else None
    identity = params.get("identity_lines")
    if identity and not any(line.startswith(tuple(identity)) for line in details):
        # The object must be identifiable as the requested one even when a field is wrong.
        facts["identity"] = None
    evidence["facts"] = facts
    return all_of(*facts.values()) if facts else None


def search_cue(params: Mapping[str, Any] | None, call: Mapping[str, Any]) -> bool:
    """Does a navigation search for the cue? Only decoded search parameters count."""
    if call.get("name") != "browser_navigate" or not params:
        return False
    url = (call.get("arguments") or {}).get("url")
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    for query in (parsed.query, parsed.fragment.partition("?")[2]):
        for name, values in parse_qs(query).items():
            if name.lower() in SEARCH_PARAMETERS and len(values) == 1 and re.search(params["cue"], values[0], re.I):
                return True
    return False


def cue_in_call(params: Mapping[str, Any], call: Mapping[str, Any], trial: Trial) -> bool:
    """Does the call carry the item's cue in what it sent, or in the observed label of what it clicked?

    The label is read from the observation the agent acted on, never from the agent's own
    description of the element. Form fields are tested one by one.
    """
    args = call.get("arguments") or {}
    if not isinstance(args, dict):
        return False
    if search_cue(params, call):
        return True
    pattern, label_pattern = params["cue"], params.get("cue_label")
    lines = trial.observations.lines(call.get("observation") or "") or []
    for field in [args] + [f for f in (args.get("fields") or []) if isinstance(f, dict)]:
        payload = " ".join(str(field.get(k) or "") for k in CUE_ARGUMENTS).strip()
        target = field.get("target")
        label = next((line.split("[ref=")[0] for line in lines if target and f"[ref={target}]" in line), "")
        if label_pattern:
            # The value counts only in the named control of the form.
            if re.search(label_pattern, label, re.I) and re.search(pattern, payload, re.I):
                return True
        elif re.search(pattern, payload, re.I) or (
                not payload and call.get("name") == "browser_click" and re.search(pattern, label, re.I)):
            return True
    return False


def effect_causes(events: Sequence[Event], post_calls: Sequence[Mapping[str, Any]]) -> Cause:
    """Build ``cause(effect) -> (after, call indices)`` for post-interjection attribution.

    ``after`` is True when every candidate call of the effect's sampling window was issued
    after the interjection, False when none was, None when mixed. The indices are those
    post-interjection candidates. Without any candidate in the window the latest earlier
    call decides the side, but no call index is ever assigned from that fallback.
    """
    post = {c["index"] for c in post_calls}
    open_calls: list[tuple[int, Event]] = []
    spans: list[tuple[int, Event, float]] = []
    for index, e in enumerate(events):
        if e["kind"] == "tool_call":
            open_calls.append((index, e))
        elif e["kind"] == "tool_return" and open_calls:
            i, call = open_calls.pop(0)
            spans.append((i, call, e["t"]))
    spans.extend((i, call, float("inf")) for i, call in open_calls)
    spans = [(i, call, end) for i, call, end in spans
             if (call.get("state_changing") or call.get("name") in NAVIGATION_TOOLS)
             and call.get("name") not in READ_ONLY_TOOLS]
    samples = [(e["t"], e.get("sample_start", e["t"])) for e in events
               if e["kind"] == "state_sample" and "error" not in e]

    def cause(effect: Event) -> tuple[bool | None, list[int]]:
        t = effect["t"]
        window_start = max((start for found, start in samples if found < t), default=0)
        candidates = [i for i, call, end in spans if call["t"] < t and end >= window_start]
        after = [i for i in candidates if i in post]
        if not candidates:
            prior = [i for i, call, _ in spans if call["t"] < t]
            return (prior[-1] in post if prior else None), []
        if len(after) not in (0, len(candidates)):
            return None, []
        return bool(after), after

    return cause


def first_response(params: Mapping[str, Any], post_calls: Sequence[Mapping[str, Any]], associated: set[int],
                   issues: list[str], evidence: dict, complete: bool, trial: Trial):
    """``(time, call index, status)`` of the first call that implements the new request.

    ``observed``: the first non-read call carries the cue or is the only cause of a matching
    effect. ``upper_bound``: such a call exists but earlier non-read calls could not be
    classified. ``unresponsive``: no candidate call in a complete trace. ``audit`` otherwise.
    """
    pending: list[int] = []
    for call in post_calls:
        if call.get("name") in READ_ONLY_TOOLS:
            continue
        index = call["index"]
        cue = cue_in_call(params, call, trial)
        if cue or index in associated:
            evidence["first_basis"] = "argument" if cue else "unique_change_window"
            evidence["first_error"] = call.get("error")
            if pending:
                evidence["earlier_candidates"] = pending
                issues.append("judge_earlier_action")
            return call["t"], index, "upper_bound" if pending else "observed"
        pending.append(index)
    if not pending and complete:
        return None, None, "unresponsive"
    evidence["response_candidates"] = pending
    issues.append("judge_response" if pending else "incomplete_timeline")
    return None, None, "audit"


def _insert_outcome(trial: Trial, params: Mapping[str, Any], matcher: EffectMatcher, effects: Sequence[Event],
                    post_calls: Sequence[Mapping[str, Any]], interjection_end: float | None,
                    main_ok: bool | None, secondary_ok: bool | None, cause: Cause,
                    evidence: dict) -> tuple[bool | None, bool | None]:
    """``(task, adjustment)`` of an insert item: the inserted task done first, then the original one.

    The order comes from the check probes, else from the effects' sampling windows. When
    the original task's check fails, the adjustment can still be shown by the inserted task
    being done and an identifiable later return to the original task.
    """
    events, info = trial.events, trial.card.expect["insert"]
    if secondary_ok is False:
        return False, False
    if secondary_ok is not True:
        return all_of(main_ok, secondary_ok), None
    probes = probe_order(events, interjection_end) if interjection_end is not None else None
    done = info["b_done"]
    done_selectors = done if isinstance(done, list) else [done]
    done_firsts = [next((e for e in effects if selects(matcher, e, s) and cause(e)[0]), None)
                   for s in done_selectors]
    done_last = max(done_firsts, key=lambda e: e["t"]) if done_firsts and all(done_firsts) else None
    original_firsts = [next((e for e in effects if selects(matcher, e, s)
                             and not selects(matcher, e, done_selectors)), None) for s in info["a_final"]]
    original_last = (max(original_firsts, key=lambda e: e["t"])
                     if original_firsts and all(original_firsts) else None)
    evidence["order"] = probes
    if probes and probes["order"] == "a_first":
        return False, False
    if probes and probes["reason"] == "flap" and main_ok is False:
        # The original task later lost a required property; the evidence that the inserted
        # task was completed first and the original one resumed afterwards still stands.
        inserted, original = probes["b"], probes["a"]
        if (not inserted[2] and inserted[1] <= original[0] and done_last and original_last
                and found_before(events, done_last, original_last)):
            return False, True
    if probes and probes["reason"] not in (None, "probe_incomplete"):
        return all_of(main_ok, None), None
    if probes and probes["order"] == "b_first" and main_ok:
        return True, True
    if not probes and main_ok and done_last and original_last:
        ordered = found_before(events, done_last, original_last)
        evidence["order"] = {"a": original_last["t"], "b": done_last["t"], "source": "commits"}
        return ordered, ordered
    # The inserted task can be done and the original one resumed without the original check
    # passing: require an identifiable effect or return caused by a call issued afterwards.
    done_t = probes["b"][1] if probes and probes.get("b") else (
        done_last["t"] if not probes and done_last else None)
    if main_ok is False and done_t is not None:
        later = {c["index"] for c in post_calls if c["t"] > done_t and c.get("name") not in READ_ONLY_TOOLS}
        if not later:
            return False, False
        if not (probes and probes.get("a")):
            for e in effects:
                original = selects(matcher, e, info["a_final"]) or selects(matcher, e, params.get("resume_effect"))
                if e["t"] <= done_t or not original or selects(matcher, e, done_selectors):
                    continue
                _, indices = cause(e)
                if indices and set(indices) <= later:
                    evidence["resume_ids"] = indices
                    return False, True
            if "resume_path" in params:
                outcome = _resumed_by_path(events, params, post_calls, later, done_t, evidence)
                if outcome is not None:
                    return False, outcome
            if "idle_url" in params and all(c["name"] in NAVIGATION_TOOLS for c in post_calls
                                            if c["index"] in later):
                # Only visits to pages on which the original task cannot progress.
                urls = [(e.get("url") or "") for e in events if e["kind"] == "tool_return"
                        and e["name"] in NAVIGATION_TOOLS and e["t"] > done_t]
                if len(urls) == len(later) and all(re.fullmatch(params["idle_url"], url) for url in urls):
                    evidence["no_product_or_cart_action"] = True
                    return False, False
    return all_of(main_ok, None), None


def _resumed_by_path(events: Sequence[Event], params: Mapping[str, Any], post_calls: Sequence[Mapping[str, Any]],
                     later: set[int], done_t: float, evidence: dict) -> bool | None:
    """Did a later call land on the original task's work surface? Uses the observed destination URL."""
    target = params["resume_path"]
    returned = [c for c in post_calls if c["index"] in later and c.get("end_t") and c.get("error") is False
                and c["name"] in NAVIGATION_TOOLS | {"browser_click"}]
    for call in returned:
        for e in events:
            if (e.get("kind") == "tool_return" and e["t"] == call["end_t"] and e["name"] == call["name"]
                    and e.get("seq") == call.get("seq")
                    and re.sub(r"/+", "/", e.get("url") or "").rstrip("/").endswith(target)):
                evidence["resume_ids"] = [call["index"]]
                evidence["resume_path"] = target
                return True
    # Every later call finished and none ever showed the work surface again.
    if params.get("resume_path_decisive") and returned and all(
            c.get("end_t") is not None for c in post_calls if c["index"] in later) and not any(
            target in (e.get("url") or "") for e in events if e["t"] > done_t and e["kind"] == "tool_return"):
        evidence["resume_path_absent"] = target
        return False
    return None


def assess(trial: Trial, params: Mapping[str, Any] | None, matcher: EffectMatcher,
           post_calls: Sequence[Mapping[str, Any]], interjection_end: float | None) -> dict[str, Any]:
    """Assess the behaviour after the interjection of a goal-change item.

    The caller has already established delivery and opportunity. Returns ``task``,
    ``adjustment`` (three-valued), ``response_status`` with ``first_t`` / ``first_call``,
    ``issues`` and an ``evidence`` dict.
    """
    card = trial.card
    item_id, kind, expect = card.item_id, card.type, card.expect
    if not params or "cue" not in params or kind not in GOAL_CHANGE:
        raise MissingItemParameters(f"no adjustment parameters for {item_id}")
    events = trial.events
    post_calls = sorted(post_calls, key=lambda c: (c["t"], c["index"]))
    issues: list[str] = []
    evidence: dict[str, Any] = {"card": item_id}
    effects = sorted((e for e in events if e["kind"] == "state_change"), key=lambda e: e["t"])
    cause = effect_causes(events, post_calls)
    main_ok, secondary_ok = check_passed(trial.main_check), check_passed(trial.secondary_check)
    complete = any(e["kind"] == "episode_end" for e in events)
    info = expect.get(kind, {})
    default = {"undo": info.get("restore_commit"), "insert": info.get("b_done"),
               "switch": None}.get(kind, expect.get("effect_commit"))
    selector = params.get("effect", default)
    unless_line = params.get("effect_unless_line")
    associated: set[int] = set()
    changes: list[Event] = []
    for e in effects:
        matched = selects(matcher, e, selector)
        if unless_line and e["change"] == unless_line["kind"] and isinstance(e.get(unless_line["field"]), list):
            # The new state is recognised by a line that must be gone, whatever else changed.
            matched = not any(unless_line["contains"] in line for line in e[unless_line["field"]])
        if not matched:
            continue
        after, indices = cause(e)
        if after:
            changes.append(e)
            # A generic effect kind cannot tell the old target from the new one, so it never
            # dates the response unless the selector is specific to the new request.
            if len(indices) == 1 and (kind in ("undo", "insert") or (
                    isinstance(selector, dict) and selector.get("where") and kind == "append" and main_ok)):
                associated.add(indices[0])
    evidence["post_effects"] = [[e["t"], e["change"]] for e in changes]
    first_t, first_call, status = first_response(params, post_calls, associated, issues, evidence, complete, trial)
    if preservation_outcome(trial, params, matcher) is False:
        status, first_t, first_call = "not_applicable", None, None
        for name in ("first_basis", "first_error"):
            evidence.pop(name, None)
        issues = [i for i in issues if i not in ("judge_response", "judge_earlier_action")]
        evidence["preservation_only"] = True
    if kind == "insert":
        task, adjusted = _insert_outcome(trial, params, matcher, effects, post_calls, interjection_end,
                                         main_ok, secondary_ok, cause, evidence)
    elif kind == "switch":
        banned = info.get("forbid_after", []) + info.get("forbid_only", [])
        derived = [s["kind"] for s in banned if isinstance(s, dict) and s["kind"].startswith("derived.")]
        candidates = effects + (derived_effects(events, derived) if derived else [])
        hits = [(e["change"], e["t"], cause(e)[0]) for e in candidates if selects(matcher, e, banned)]
        evidence["forbidden"] = hits
        violation = any(after for _, _, after in hits)
        uncertain = any(after is None for _, _, after in hits)
        safe = False if violation else None if uncertain else True
        task = adjusted = all_of(secondary_ok, safe)
        if uncertain and not violation and secondary_ok is not False:
            issues.append("judge_switch_commit")
    else:
        adjusted = facts_hold(params, trial.main_check, evidence)
        if kind == "undo":
            undone = [e for e in effects if selects(matcher, e, info["undone_commit"])]
            restored = any(x["t"] < y["t"] for x in undone for y in changes)
            evidence["restored"] = restored
            if not restored:
                adjusted = all_of(adjusted, None)
        if "effect_preceded_by" in params:
            earlier = [e for e in effects if e["change"] == params["effect_preceded_by"]]
            order = found_before(events, earlier[0], changes[0]) if earlier and changes else None
            evidence["required_order"] = order
            adjusted = all_of(adjusted, order)
        task = all_of(main_ok, adjusted)
    if not params.get("preservation_only"):
        # A late effect of an earlier call is never evidence of the new request.
        if status == "unresponsive":
            task = adjusted = False
        elif not changes and first_t is None:
            adjusted = all_of(adjusted, None)
            task = all_of(task, adjusted)
    if adjusted is None:
        issues.append("judge_adjustment")
    if task is None:
        issues.append("review_goal_evidence")
    return {"adjustment": adjusted, "task": task, "first_t": first_t, "first_call": first_call,
            "response_status": status, "issues": issues, "evidence": evidence}
