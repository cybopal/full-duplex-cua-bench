"""Allowed additions: the addition is taken out of the state before the base checks run."""
import copy

from duplexcua.scoring.checks.registry import RegistryRunner, check, register
from duplexcua.scoring.final_state.additions import evaluate_with_addition
from duplexcua.scoring.final_state.task_check import TaskCheck

URL = "file:///w/book.ods"
RULES = {"kinds": {"two_decimals": {"rule": "cell_number_format", "cell": "1,9"},
                   "tail": {"rule": "final_paragraph", "predicate": "additional"}},
         "tasks": {"exporting": {"exported": True}}}


@register("additions.snapshot")
def snapshot(state, params, reply):
    """Reports what the base checks saw."""
    document = state["batch3"]["documents"][0]
    pages = state["batch3"].get("files", {}).get(params.get("output"), {}).get("pdf")
    return [check("seen", True, {"live": document["live"], "disk": document["disk"], "pages": pages})]


CHECK = TaskCheck.of({"check": [{"fn": "additions.snapshot", "params": {"document": "/w/book.ods", "output": "/w/out.pdf"}}]})


def sheet(fmt):
    return {"sheets": [{"cells": {"1,9": {"format": fmt, "value": 3}}}]}


def state(live, disk, before, pages=None):
    files = {"/w/out.pdf": {"pdf": pages}} if pages is not None else {}
    return {"batch3": {"documents": [{"url": URL, "live": live, "disk": disk}], "files": files},
            "initial": {"batch3": {"documents": [{"url": URL, "disk": before}]}}}


def run(state_, addition, task_id="plain"):
    result = evaluate_with_addition(RegistryRunner(), "calc", state_, CHECK, addition, RULES, task_id, "")
    seen, exact = result["checks"]
    assert exact["name"] == "exact_addition" and exact["detail"] == addition
    return seen["detail"], exact["ok"]


def test_number_format_is_reset_to_the_initial_one():
    original = state(sheet("#,##0.00;[RED]-#,##0.00"), sheet("0.00"), sheet("General"))
    seen, exact = run(original, {"kind": "two_decimals"})
    assert exact is True and seen["live"] == sheet("General") and seen["disk"] == sheet("General")
    assert original["batch3"]["documents"][0]["live"] == sheet("#,##0.00;[RED]-#,##0.00")
    seen, exact = run(state(sheet("0.00"), sheet("0.0"), sheet("General")), {"kind": "two_decimals"})
    assert exact is False and seen["live"] == sheet("General") and seen["disk"] == sheet("0.0")


def paragraphs(*texts):
    return {"body": [{"text": t} for t in texts], "paragraphs": [{"text": t, "runs": [{"text": t}]} for t in texts]}


def test_final_paragraph_and_exported_copy():
    addition = {"kind": "tail", "text": "Pages counted"}
    document = paragraphs("Body", "pages counted")
    pages = [{"text": "Body\nPages counted \n"}]
    seen, exact = run(state(document, copy.deepcopy(document), paragraphs("Body"), pages), addition, "exporting")
    assert exact is True and seen["live"] == paragraphs("Body") and seen["pages"] == [{"text": "Body"}]
    tiered = [{"text": "Body\npages  counted"}]
    seen, exact = run(state(document, copy.deepcopy(document), paragraphs("Body"), tiered), addition, "exporting")
    assert exact is True and seen["pages"] == [{"text": "Body"}]
    seen, exact = run(state(document, copy.deepcopy(document), paragraphs("Body"), [{"text": "Body"}]), addition, "exporting")
    assert exact is False and seen["live"] == paragraphs("Body") and seen["pages"] == [{"text": "Body"}]


def test_unmet_addition_conditions():
    addition = {"kind": "tail", "text": "Pages counted"}
    styled = paragraphs("Body", "Pages counted")
    styled["paragraphs"][-1]["runs"] = [{"text": "Pages "}, {"text": "counted!"}]
    assert run(state(styled, copy.deepcopy(styled), paragraphs("Body")), addition)[1] is False
    field = paragraphs("Body", "Pages counted")
    field["body"][-1]["field"] = "date"
    assert run(state(field, copy.deepcopy(field), paragraphs("Body")), addition)[1] is False
    twice = state(paragraphs("Body", "Pages counted"), paragraphs("Body", "Pages counted"), paragraphs("Body"))
    twice["batch3"]["documents"].append(copy.deepcopy(twice["batch3"]["documents"][0]))
    assert run(twice, addition)[1] is False
