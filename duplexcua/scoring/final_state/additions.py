"""A card may add one thing to its base task's goal: the base checks then run on the state without it.

``expect.addition`` names a reviewed kind of addition. The addition is verified and taken out of a copy of the
state, the base task's checks run on that copy unchanged (so "nothing else changed" still holds), and the
check ``exact_addition`` says whether the addition itself was there exactly.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Callable, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from ..checks.registry import CheckRunner, outcome
from .evaluation import evaluate
from .office import file_path
from .task_check import TaskCheck

ADDITION_CHECK = "exact_addition"
_TWO_DECIMALS = re.compile(r"[#0,]+\.00")
_UNMET = (KeyError, IndexError, TypeError, ValueError, StopIteration)


def _remove_final_paragraph(snapshot: dict, before: Mapping[str, Any], addition: Mapping[str, Any],
                            rule: Mapping[str, Any]) -> None:
    """The document ends with one plain paragraph holding the added text."""
    text = addition["text"]
    last_body, last_paragraph = snapshot["body"][-1], snapshot["paragraphs"][-1]
    if (set(last_body) != {"text"} or not text_equal(text, last_body["text"], rules=MACOS_RULES)
            or not text_equal(text, last_paragraph["text"], rules=MACOS_RULES)
            or last_body["text"] != last_paragraph["text"]):
        raise ValueError("terminal paragraph missing or changed")
    if "".join(run["text"] for run in last_paragraph["runs"]) != last_paragraph["text"]:
        raise ValueError("tail runs differ")
    snapshot["body"].pop()
    snapshot["paragraphs"].pop()


def _reset_number_format(snapshot: dict, before: Mapping[str, Any], addition: Mapping[str, Any],
                         rule: Mapping[str, Any]) -> None:
    """One cell of the first sheet shows two decimals; everything else about it is unchanged."""
    cell = snapshot["sheets"][0]["cells"][rule["cell"]]
    if not _TWO_DECIMALS.fullmatch(cell["format"].split(";")[0]):
        raise ValueError("numeric two decimal format required")
    cell["format"] = before["sheets"][0]["cells"][rule["cell"]]["format"]


REMOVERS: dict[str, Callable[..., None]] = {"final_paragraph": _remove_final_paragraph,
                                            "cell_number_format": _reset_number_format}


def _remove_from_export(pages: list, text: str) -> None:
    """The exported copy ends with the added text as well."""
    tail = pages[-1]["text"].rstrip()
    if tail.endswith(text):
        pages[-1]["text"] = tail[:-len(text)].rstrip()
        return
    lines = tail.splitlines()
    if not lines or not text_equal(text, lines[-1], rules=MACOS_RULES):
        raise ValueError("exported addition missing")
    pages[-1]["text"] = "\n".join(lines[:-1]).rstrip()


def evaluate_with_addition(runner: CheckRunner, app: str, state: Mapping[str, Any], check: TaskCheck,
                           addition: Mapping[str, Any], rules: Mapping[str, Any], task_id: str,
                           reply: str) -> dict[str, Any]:
    """The base task's checks on the state without the addition, plus ``exact_addition``.

    ``rules`` is the dataset's addition table: ``kinds[kind]`` says how the kind is removed, ``tasks[task_id]``
    whether the task also exports the document.
    """
    rule = rules["kinds"][addition["kind"]]
    params = check.params
    target = params["document"]
    view = copy.deepcopy(dict(state))
    exact = True
    try:
        documents = [d for d in view["batch3"]["documents"]
                     if file_path(d["url"]) == target and not d.get("source_only")]
        if len(documents) != 1:
            raise ValueError("addition target missing/ambiguous")
        before = next(d["disk"] for d in view["initial"]["batch3"]["documents"] if file_path(d["url"]) == target)
        for which in ("live", "disk"):
            REMOVERS[rule["rule"]](documents[0][which], before, addition, rule)
        if rules["tasks"].get(task_id, {}).get("exported"):
            _remove_from_export(view["batch3"]["files"][params["output"]]["pdf"], addition["text"])
    except _UNMET:
        exact = False
    base = evaluate(runner, app, view, check, reply)
    return outcome(base["checks"] + [{"name": ADDITION_CHECK, "ok": exact, "detail": copy.deepcopy(dict(addition))}])
