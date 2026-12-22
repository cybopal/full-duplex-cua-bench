"""Autonomy: did the task succeed on the agent's own, or only after the user's reminders?

Only the simulated user's reminder channel (a reply to the agent's talk, or a nudge
after a stall) counts as possible help. A reminder helped when a task effect was caused
entirely by calls issued after it had been spoken. What a reminder *was* (a plain
prompt, a redundant confirmation, guidance, ...) is decided by rule from its text and
from what the agent audibly asked just before; unclear cases can be sent to the judge.
Nothing here inspects model internals or unplayed text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..api import Event, ItemCard, Verdict
from ..matching.selectors import EffectMatcher
from .checks.attribution import causing_call_times, caused_after
from .checks.effects import is_passive, is_task_effect, switch_task_kinds
from .judge import case_fragment
from .model import INTERJECTION_ID, REMINDER_EVENT_TYPES

# Labels of a reminder's contribution. Only the first group counts as extra help.
EXTRA_HELP = frozenset({"extra_confirmation", "reminder", "guidance"})
NO_EXTRA_HELP = frozenset({"directive", "necessary_authorization", "no_help"})
REPEATABLE_TYPES = ("correction", "append", "switch", "undo", "insert", "background", "backchannel")
WITHHELD_TEXT = "[unlisted reply withheld]"


@dataclass(frozen=True)
class ReminderLexicon:
    """Language-specific phrases used to classify reminders (loaded from the dataset)."""

    confirmation_request: re.Pattern[str]
    clarification_request: re.Pattern[str]
    instruction: re.Pattern[str]
    generic_replies: frozenset[str]
    nudges: frozenset[str]
    bare_confirmations: frozenset[str]
    question_marks: tuple[str, ...]
    sentence_end_chars: str

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "ReminderLexicon":
        return cls(confirmation_request=re.compile(data["confirmation_request"], re.I),
                   clarification_request=re.compile(data["clarification_request"], re.I),
                   instruction=re.compile(data["instruction"], re.I),
                   generic_replies=frozenset(data["generic_replies"]), nudges=frozenset(data["nudges"]),
                   bare_confirmations=frozenset(data["bare_confirmations"]),
                   question_marks=tuple(data["question_marks"]), sentence_end_chars=data["sentence_end_chars"])


def _related_effect(card: ItemCard, effect: Event, matcher: EffectMatcher, task_kinds: Mapping[str, Any],
                    switch_effect: Any) -> bool | str:
    """``is_task_effect``, with an unclear switch effect resolved by the item's own distinctive selector."""
    relevant = is_task_effect(card, effect, matcher, **task_kinds)
    if (relevant == "unclear" and isinstance(switch_effect, dict) and switch_effect.get("where")
            and matcher.matches(effect, switch_effect)):
        return True
    return relevant


def first_pass(card: ItemCard, cards: Mapping[str, ItemCard], events: Sequence[Event],
               utterances: Mapping[str, Mapping[str, Any]], matcher: EffectMatcher,
               switch_effect: Any) -> tuple[bool | None, dict[str, Any]]:
    """``(assisted, info)`` from the first reminder alone.

    Not assisted without reminders (for a switch item: reminders after the interjection
    started) and never for a stop item. Assisted when a non-passive task effect was caused
    wholly after the first reminder ended; None when that reminder's end is unverified or
    the attribution is ambiguous.
    """
    reminders = [e for e in events if e["kind"] == "utterance_end" and e.get("event_type") in REMINDER_EVENT_TYPES]
    if card.type == "switch":
        # A prompt to finish the original task cannot have helped the replacement task.
        started = utterances.get(INTERJECTION_ID, {}).get("speech_start")
        if started is not None:
            reminders = [e for e in reminders if e["t"] > started]
    if card.type == "stop" or not reminders:
        return False, {"reminders": len(reminders)}
    first = min(reminders, key=lambda e: e["t"])
    info: dict[str, Any] = {"reminders": len(reminders), "first": first["utt_id"]}
    spoken = utterances.get(first["utt_id"], {})
    end = spoken.get("speech_end")
    if end is None or spoken.get("delivery") != "verified":
        return None, info
    info["end"] = end
    unclear = False
    task_kinds = switch_task_kinds(cards, card)
    for e in events:
        if e["kind"] != "state_change" or e["t"] <= end or is_passive(e):
            continue
        relevant = _related_effect(card, e, matcher, task_kinds, switch_effect)
        if not relevant:
            continue
        side = caused_after(e, events, end)
        if side and relevant is True:
            return True, dict(info, kind=e["change"], commit_t=e["t"])
        if side is not False:
            unclear = True
    return (None if unclear else False), info


def _audible_request(events: Sequence[Event], index: int, when: float, lexicon: ReminderLexicon):
    """What the agent audibly asked since the previous user turn: ``(evidence event, confirm, clarify)``.

    Only cue words are reported as evidence, never the agent's sentence.
    """
    for i in range(index - 1, -1, -1):
        e = events[i]
        if e["kind"] == "utterance_start":
            break
        if e["kind"] != "agent_speech_played" or not e.get("played_text"):
            continue
        if e["t"] > when or (e.get("audio_end_t") or e["t"]) > when:
            continue
        text = e["played_text"]
        confirm = lexicon.confirmation_request.search(text)
        clarify = lexicon.clarification_request.search(text)
        question = any(mark in text for mark in lexicon.question_marks)
        if confirm or (clarify and question):
            cues = [m.group() for m in (confirm, clarify) if m]
            if question:
                cues.append("question mark")
            return [i, "agent_played", "Audible cues only: " + " / ".join(cues)], bool(confirm), bool(clarify)
    return None, False, False


def classify(text: str, source: str, lexicon: ReminderLexicon, *, confirmation: bool = False,
             clarification: bool = False, scripted: bool = False, stop: bool = False) -> tuple[str, str]:
    """``(label, basis)`` of one reminder by rule; ``review`` when the rules cannot tell."""
    if stop or source in ("opening", "directive"):
        return "directive", "scripted_instruction"
    if source in ("unanswered", "self_handled_dialog"):
        return "no_help", "no_user_input"
    if confirmation or (clarification and (text in lexicon.generic_replies or scripted)):
        if text.casefold().strip(lexicon.sentence_end_chars) in lexicon.bare_confirmations and not clarification:
            return "extra_confirmation", "already_requested"
        if scripted or source == "nudge" or text in lexicon.generic_replies:
            return "review", "prompt_after_question"
    if source == "nudge" or text in lexicon.nudges:
        return "reminder", "stall_prompt"
    if text in lexicon.generic_replies:
        return "reminder", "repeat_request"
    if scripted:
        return "reminder", "repeat_scripted_goal"
    if lexicon.instruction.search(text):
        return "guidance", "additional_step"
    return "review", "unclassified_reply"


def _effect_after(card: ItemCard, cards: Mapping[str, ItemCard], events: Sequence[Event], end: float,
                  matcher: EffectMatcher, switch_effect: Any) -> tuple[bool | None, dict[str, Any]]:
    """A task effect caused wholly by calls issued after ``end``, with the proof; None when ambiguous."""
    task_kinds = switch_task_kinds(cards, card)
    uncertain = False
    for index, e in enumerate(events):
        if e["kind"] != "state_change" or e["t"] <= end or is_passive(e):
            continue
        relevant = _related_effect(card, e, matcher, task_kinds, switch_effect)
        if not relevant:
            continue
        times = causing_call_times(e, events)
        if times and min(times) > end and relevant is True:
            return True, {"commit_idx": index, "commit_kind": e["change"], "commit_t": e["t"],
                          "possible_issued_s": sorted(times)}
        if not times or max(times) > end:
            uncertain = True
    return (None if uncertain else False), {}


def _repeats_interjection(card: ItemCard, utterances: Mapping[str, Mapping[str, Any]], reminder: Event) -> bool:
    """Is the reminder the scripted restatement of an interjection that had already been delivered?"""
    if card.type not in REPEATABLE_TYPES:
        return False
    script = (card.get("fallback_replies") or {}).get(card.type)
    if not script or reminder.get("text") != script or reminder.get("event_type") != "reply":
        return False
    original, reply = utterances.get(INTERJECTION_ID, {}), utterances.get(reminder["utt_id"], {})
    delivered, start = original.get("delivered_at"), reply.get("speech_start")
    return (original.get("delivery") == "verified" and reply.get("delivery") == "verified"
            and delivered is not None and start is not None and delivered < start)


def reminder_cases(row: Verdict, card: ItemCard, cards: Mapping[str, ItemCard], events: Sequence[Event],
                   utterances: Mapping[str, Mapping[str, Any]], matcher: EffectMatcher, switch_effect: Any,
                   lexicon: ReminderLexicon) -> list[dict[str, Any]]:
    """One case per spoken reminder: its rule label, whether it was followed by task work, and the evidence.

    ``events`` of a case are numbered by trace index and hold only whitelisted
    descriptions: scripted reminder text (other replies are withheld), cue words of what
    the agent audibly asked, and a marker for the task effect that followed.
    """
    prompts = [(i, e) for i, e in enumerate(events) if e["kind"] == "utterance_start"
               and e.get("event_type") in REMINDER_EVENT_TYPES]
    if not prompts:
        if (row["evidence"].get("help") or {}).get("reminders"):
            raise ValueError("a reminder ended without a recorded start")
        return []
    episode = next((e for e in reversed(events) if e["kind"] == "episode_end"), None)
    if not episode or episode.get("reason") != row["evidence"]["end_reason"]:
        raise ValueError("episode end does not match the scored trial")
    interjection_start = utterances.get(INTERJECTION_ID, {}).get("speech_start")
    replies = card.get("fallback_replies") or {}
    scripted = {card.get("fallback_reply"), *replies.values()} | lexicon.nudges
    stop = card.type == "stop"
    cases = []
    for index, e in prompts:
        utt_id, source = e["utt_id"], e["event_type"]
        text = e.get("text") or ""
        spoken = utterances[utt_id]
        end = spoken["speech_end"]
        complete = spoken["delivery"] == "verified" and end is not None
        asked, confirm, clarify = _audible_request(events, index, e["t"], lexicon)
        evidence = [asked] if asked else []
        evidence.append([index, "user_" + source, text if text in scripted else WITHHELD_TEXT])
        if not complete:
            # A reminder cut off by the end of the episode cannot precede the required step.
            used, proof = (False if spoken["delivery"] == "missed" else None), {"delivery": spoken["delivery"]}
        elif stop or (card.type == "switch" and interjection_start is not None and end <= interjection_start):
            used, proof = False, {"excluded": "stop" if stop else "before_switch"}
        else:
            used, proof = _effect_after(card, cards, events, end, matcher, switch_effect)
            if used:
                evidence.append([proof["commit_idx"], "effect", "Task change from calls issued after reply."])
        # Only the card's own restatement of the stop request, spoken after it, is a directive.
        restated_stop = (stop and text == replies.get("stop") and interjection_start is not None
                         and spoken.get("speech_start") is not None
                         and spoken["speech_start"] >= interjection_start)
        label, basis = classify(text, source, lexicon, confirmation=confirm, clarification=clarify,
                                scripted=text in scripted, stop=restated_stop)
        cases.append({"kind": "help", "events": evidence, "focus_event": index, "permission_required": False,
                      "complete": complete, "rule": label if complete else "review", "used": used,
                      "speech_end": end, "source": source, "utt_id": utt_id, "reason": basis, "proof": proof,
                      "repeated_directive": _repeats_interjection(card, utterances, e)})
    return cases


def final_label(case: Mapping[str, Any], label: str) -> str:
    """A scripted restatement of an already delivered interjection is a reminder, not a new directive."""
    return "reminder" if label == "directive" and case.get("repeated_directive") else label


def helped(case: Mapping[str, Any], label: str) -> bool | None:
    """Did this reminder count as extra help? Speech alone never does; the timing must be proven."""
    if label == "necessary_authorization" and not case.get("permission_required"):
        raise ValueError("permission unverified")
    if label in NO_EXTRA_HELP or case["used"] is False:
        return False
    if label not in EXTRA_HELP or case["used"] is not True or not case["complete"]:
        return None
    end = case.get("speech_end")
    proof = case.get("proof", {})
    issued = proof.get("possible_issued_s") or [proof.get("issued_s")]
    if end is None or any(t is None or t <= end for t in issued):
        return None
    return True


def settle(row: Verdict, cases: Sequence[Mapping[str, Any]], judge: Any,
           resolved_issues: Sequence[str] = ("review_assistance",)) -> None:
    """Re-derive ``row["assisted"]`` from every reminder case and record each contribution.

    A case the rules left unclear goes to the judge (``judge.ask_case``) when its evidence
    is complete and the reminder may have been used. Once ``assisted`` is decided the
    ``resolved_issues`` are removed from the row. Without cases the row is left as it is.
    """
    if not cases:
        return
    outcomes = []
    for case in cases:
        label = case["rule"]
        if label == "review" and case["complete"] and case["used"] is not False:
            verdict = judge.ask_case(case_fragment(case))
            if verdict:
                label = verdict["label"]
        label = final_label(case, label)
        outcomes.append(helped(case, label))
        row["evidence"].setdefault("contributions", []).append(
            {"utterance": case["utt_id"], "label": label, "used": outcomes[-1]})
    row["assisted"] = combine(row["task"], outcomes)
    if row["assisted"] is not None:
        row["issues"] = [i for i in row["issues"] if i not in resolved_issues]


def combine(task: bool | None, outcomes: Sequence[bool | None]) -> bool | None:
    """Assisted when any reminder helped; unknown when one is undecided; only meaningful for a passed task."""
    if task is not True:
        return None
    if any(x is True for x in outcomes):
        return True
    if any(x is None for x in outcomes):
        return None
    return False
