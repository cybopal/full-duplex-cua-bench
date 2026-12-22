"""Spreadsheet snapshots: list validation, a named range with its sum, cells and sheets."""
import copy

import pytest

from duplexcua.scoring.checks import snapshot_calc  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner
from duplexcua.scoring.checks.snapshot_sheets import (
    cell, cell_key, column_index, position, range_bounds, range_keys, sheet_equal)

RUNNER = RegistryRunner()
PATH = "/w/costs.sheet"
BASE = {"section": "app", "document": PATH}
SOURCE = "source_preservation:" + PATH


def number(value):
    return {"type": "VALUE", "text": str(value), "formula": str(value), "value": value, "style": "Default",
            "format": "0"}


def label(text):
    return {"type": "TEXT", "text": text, "formula": text, "value": 0, "style": "Default", "format": "@"}


def sheet(name, cells):
    return {"name": name, "cells": cells, "names": {}, "name_ranges": {}, "print_ranges": [], "repeat_rows": False,
            "title_rows": [0, 0, 0, 0, 0], "page": {"ScaleToPagesX": 0, "ScaleToPagesY": 0}}


def workbook():
    first = sheet("Costs", {"0,0": label("Item"), "1,0": label("Cost"), "2,0": label("State"),
                            "0,1": label("Rail"), "1,1": number(40), "2,1": label(""),
                            "0,2": label("Room"), "1,2": number(60), "2,2": label(""),
                            "1,3": number(0)})
    return {"kind": "calc", "sheets": [first, sheet("Notes", {"0,0": label("n")})], "names": {}, "name_ranges": {}}


def state(saved, original, files=None):
    opened = {"url": "file://" + PATH, "live": saved, "disk": saved, "modified": False}
    before = {"url": "file://" + PATH, "live": original, "disk": original, "modified": False}
    return {"app": {"documents": [opened], "files": files or {}},
            "initial": {"app": {"documents": [before], "files": {}}}}


def run(fn, params, *args):
    entry = {"fn": fn, "params": {**BASE, **params}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state(*args), [entry], "")["checks"]}


# --- addresses and sheets -----------------------------------------------------------------------------------

def test_addresses():
    assert column_index("A") == 0 and column_index("Z") == 25 and column_index("AB") == 27
    assert position("B10") == (1, 9) and cell_key("AA3") == "26,2"
    assert range_bounds("B2:C4") == [1, 1, 2, 3]
    assert range_keys("B2:C3") == ["1,1", "2,1", "1,2", "2,2"]
    assert cell({"cells": {"1,9": 5}}, "B10") == 5 and cell({"cells": {}}, "B10") is None
    with pytest.raises(TypeError):
        cell_key("b10")


def test_sheet_equal_ignores_what_saving_rewrites():
    one = sheet("S", {"0,0": number(1), "1,0": {**number(2), "type": "FORMULA", "formula": "=A1+1"}, "2,0": label("x")})
    other = copy.deepcopy(one)
    other["cells"]["0,0"].update(text="1.00", formula="1.0")
    other["cells"]["1,0"]["text"] = "2.00"
    assert sheet_equal(one, other)
    other["cells"]["1,0"]["formula"] = "=A1+2"
    assert not sheet_equal(one, other) and sheet_equal(one, other, omit=["1,0"])
    other = copy.deepcopy(one)
    other["cells"]["2,0"]["text"] = "X"
    assert not sheet_equal(one, other)
    other = copy.deepcopy(one)
    other["cells"]["3,0"] = label("new")
    assert not sheet_equal(one, other) and sheet_equal(one, other, omit=("3,0",))
    other = copy.deepcopy(one)
    other["names"] = {"n": "A1"}
    assert not sheet_equal(one, other) and sheet_equal(one, other, ignore=("names",))
    with pytest.raises(AttributeError):
        sheet_equal(sheet("S", {"0,0": "x"}), sheet("S", {"0,0": "x"}))


# --- list validation ------------------------------------------------------------------------------------------

VALIDATION = {"validation_range": "C2:C3", "validation_values": ["Open", "Paid"], "validation_check": "state_list",
              "entry_cell": "C2", "entry_text": "Open", "entry_check": "first_open"}


def validated(original, formula='"Open";"Paid"', **rule):
    saved = copy.deepcopy(original)
    for key in ("2,1", "2,2"):
        saved["sheets"][0]["cells"][key]["validation"] = {
            "type": "LIST", "formula1": formula, "show_list": 1, "show_error": True, "alert": "STOP", **rule}
    saved["sheets"][0]["cells"]["2,1"].update(text="Open", formula="Open")
    return saved


def validation_original():
    original = workbook()
    for key in ("2,1", "2,2"):
        original["sheets"][0]["cells"][key]["validation"] = {"type": "ANY"}
    return original


def test_list_validation():
    original = validation_original()
    assert run("snapshot_calc.list_validation", VALIDATION, validated(original), original) == {
        "saved_live_matches_disk": True, "sheet_inventory": True, "state_list": True, "first_open": True,
        "cells_and_formats_preserved": True, "other_sheets_preserved": True, "other_names_preserved": True,
        SOURCE: True}


def test_validation_rule_variants():
    original = validation_original()
    check = lambda saved: run("snapshot_calc.list_validation", VALIDATION, saved, original)["state_list"]  # noqa: E731
    assert check(validated(original, "paid\nopen", show_list=2)) is True
    for saved in (validated(original, '"Open";"Paid";"Late"'), validated(original, '"Open";"Open"'),
                  validated(original, '"Open";"Payed"'), validated(original, type="RANGE"),
                  validated(original, show_list=0), validated(original, show_error=1),
                  validated(original, alert="WARNING")):
        assert check(saved) is False
    partly = validated(original)
    partly["sheets"][0]["cells"]["2,2"]["validation"] = {"type": "ANY"}
    assert check(partly) is False


def test_entry_and_preservation_around_the_validation():
    original = validation_original()
    check = lambda saved: run("snapshot_calc.list_validation", VALIDATION, saved, original)  # noqa: E731
    lowered = validated(original)
    lowered["sheets"][0]["cells"]["2,1"].update(text="open.", formula="open.")
    checks = check(lowered)
    assert checks["first_open"] is True and checks["cells_and_formats_preserved"] is True
    wrong = validated(original)
    wrong["sheets"][0]["cells"]["2,1"].update(text="Paid", formula="Paid")
    assert check(wrong)["first_open"] is False
    restyled = validated(original)
    restyled["sheets"][0]["cells"]["2,1"]["style"] = "Bold"
    checks = check(restyled)
    assert checks["cells_and_formats_preserved"] is False and checks[SOURCE] is False
    elsewhere = validated(original)
    elsewhere["sheets"][0]["cells"]["1,1"]["value"] = 41
    assert check(elsewhere)["cells_and_formats_preserved"] is False
    more = validated(original)
    more["sheets"].append(sheet("New", {}))
    more["sheets"][1]["cells"]["0,0"]["text"] = "m"
    more["names"]["n"] = "$Costs.$A$1"
    checks = check(more)
    assert not checks["sheet_inventory"] and not checks["other_sheets_preserved"]
    assert not checks["other_names_preserved"]
    missing = validated(original)
    del missing["sheets"][0]["cells"]["2,1"]
    with pytest.raises(TypeError):
        check(missing)
    with pytest.raises(KeyError):
        check(workbook())


# --- named range and its sum ---------------------------------------------------------------------------------

NAMED = {"range_name": "TripCosts", "range_sheet": "Costs", "range_cells": "B2:B3", "formula_cell": "B4"}


def summed(original, formula="=SUM(TripCosts)", value=100, local=False, resolved=(0, 1, 1, 1, 2),
           written="$Costs.$B$2:$B$3"):
    saved = copy.deepcopy(original)
    scope = saved["sheets"][0] if local else saved
    scope["names"]["TripCosts"] = written
    if resolved is None:
        del scope["name_ranges"]
    else:
        scope["name_ranges"]["TripCosts"] = list(resolved)
    saved["sheets"][0]["cells"]["1,3"].update(type="FORMULA", formula=formula, value=value, text=str(value))
    return saved


def test_named_range_sum():
    original = workbook()
    assert run("snapshot_calc.named_range_sum", NAMED, summed(original), original) == {
        "saved_live_matches_disk": True, "sheet_inventory": True, "named_range": True,
        "other_sheet_names_preserved": True, "named_sum_formula_value": True, "cells_and_formats_preserved": True,
        "other_sheets_preserved": True, "other_names_preserved": True, SOURCE: True}
    assert all(run("snapshot_calc.named_range_sum", NAMED, summed(original, local=True), original).values())


def test_named_range_resolution_and_spelling():
    original = workbook()
    check = lambda saved: run("snapshot_calc.named_range_sum", NAMED, saved, original)["named_range"]  # noqa: E731
    assert check(summed(original, resolved=(0, 1, 1, 1, 3))) is False
    assert check(summed(original, resolved=(1, 1, 1, 1, 2))) is False
    assert check(summed(original, resolved=None)) is True
    assert check(summed(original, resolved=None, written="$B$2:$B$3")) is True
    assert check(summed(original, resolved=None, written="$'Costs'.$B$2:$B$3", local=True)) is True
    assert check(summed(original, resolved=None, written="$Costs.$B$2:$B$4")) is False
    renamed = summed(original, resolved=None)
    renamed["sheets"][0]["name"] = "Other"
    assert check(renamed) is False
    unnamed = copy.deepcopy(original)
    unnamed["sheets"][0]["cells"]["1,3"].update(type="FORMULA", formula="=SUM(B2:B3)", value=100)
    checks = run("snapshot_calc.named_range_sum", NAMED, unnamed, original)
    assert checks["named_range"] is False and checks["named_sum_formula_value"] is False


def test_sum_formula_value_and_preservation():
    original = workbook()
    check = lambda saved: run("snapshot_calc.named_range_sum", NAMED, saved, original)  # noqa: E731
    for formula in ("=sum( tripcosts )", "=SUM((TripCosts))", "=SUM(+TripCosts)"):
        assert check(summed(original, formula))["named_sum_formula_value"] is True
    assert check(summed(original, "=SUM(B2:B3)"))["named_sum_formula_value"] is False
    assert check(summed(original, value=99))["named_sum_formula_value"] is False
    typed = summed(original)
    typed["sheets"][0]["cells"]["1,3"]["type"] = "TEXT"
    assert check(typed)["named_sum_formula_value"] is False
    restyled = summed(original)
    restyled["sheets"][0]["cells"]["1,3"]["format"] = "0.00"
    checks = check(restyled)
    assert checks["cells_and_formats_preserved"] is False and checks[SOURCE] is False
    extra = summed(original)
    extra["names"]["Other"] = "$Costs.$A$1"
    extra["sheets"][0]["names"]["Local"] = "$A$1"
    checks = check(extra)
    assert checks["other_names_preserved"] is False and checks["other_sheet_names_preserved"] is False
    assert checks["cells_and_formats_preserved"] is True
    empty = summed(original)
    del empty["sheets"][0]["cells"]["1,3"]
    with pytest.raises(TypeError):
        check(empty)
