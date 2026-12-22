"""Row formula columns and currency number formats."""
import pytest

from duplexcua.scoring.checks.calc_formats import is_us_dollar_format
from duplexcua.scoring.checks.calc_formulas import references_own_row
from tests.scoring.calc_support import named, run, state

DOLLARS = "[$$-409]#,##0.00;[RED]-[$$-409]#,##0.00"
PARAMS = {"sheet": "Stock", "cells": "E2:E4", "operand_columns": ["C", "D"], "expected_values": [10.0, 18.0, 5.0],
          "number_format": {"currency": "USD", "decimals": 2},
          "formula_check": "formulas", "value_check": "values", "format_check": "formats"}


@pytest.mark.parametrize("code", ["$#,##0.00", DOLLARS, "[$$-0409]0.00", "#,##0.00 [$USD]", "usd 0.00",
                                  "$0.00;-$0.000"])
def test_dollar_formats_with_two_decimals(code):
    assert is_us_dollar_format(code, 2)


@pytest.mark.parametrize("code", ["", "0.00", "General", "$0", "$0.0", "$0.000", "$0.00%", "[$$-1009]0.00",
                                  "[$$-C09]0.00", "CA$0.00", "0.00 CAD", "[$€-407]0.00", "£0.00", "R$ 0.00",
                                  "$0.0;$0.00"])
def test_other_formats(code):
    assert not is_us_dollar_format(code, 2)


def test_whole_dollars():
    assert is_us_dollar_format("$#,##0", 0) and not is_us_dollar_format("$#,##0.00", 0)
    assert is_us_dollar_format("$#,##0;-$0.0", 0)


def test_a_format_that_is_not_text_is_an_error():
    with pytest.raises(TypeError):
        is_us_dollar_format(12, 2)


@pytest.mark.parametrize("formula", ["=C7*D7", "=$C7*$D7", "=C$7*D$7", "=product(c7,d7)", "=(D7)+C7-C7",
                                     "=C7*D7+A1", "=Other.C7*D7"])
def test_formulas_over_the_own_row(formula):
    assert references_own_row(formula, 7, ["C", "D"])


@pytest.mark.parametrize("formula", ["C7*D7", "=C7*C7", "=D7", "=C7*D8", "=C7*D7+C1", "=C70*D7", "=AC7*D7", "=12",
                                     "", None, "=C7*D77+D7"])
def test_formulas_that_are_not(formula):
    assert not references_own_row(formula, 7, ["C", "D"])


def test_formula_columns_of_several_letters():
    assert references_own_row("=AA3+B3", 3, ["AA", "B"]) and not references_own_row("=A3+B3", 3, ["AA", "B"])
    with pytest.raises(AttributeError):
        references_own_row(["=C7"], 7, ["C"])


def solved(**edit):
    st = state()
    for index, row in enumerate(named(st, "Stock")["rows"][1:], start=2):
        value = row[2]["value"] * row[3]["value"]
        row.append({"type": "FORMULA", "value": value, "string": str(value), "formula": f"=C{index}*D{index}",
                    "number_format": DOLLARS, "back_color": -1, **edit})
    return st


def outcomes(st, **params):
    return dict(run("calc.formula_column", st, **{**PARAMS, **params}))


def test_formula_column_solved():
    assert list(outcomes(solved())) == ["formulas", "values", "formats"]
    assert outcomes(solved()) == {"formulas": True, "values": True, "formats": True}


def test_each_check_fails_on_its_own():
    assert outcomes(solved(formula="=C2*D2")) == {"formulas": False, "values": True, "formats": True}
    assert outcomes(solved(type="VALUE")) == {"formulas": False, "values": True, "formats": True}
    assert outcomes(solved(number_format="0.00")) == {"formulas": True, "values": True, "formats": False}
    st = solved()
    named(st, "Stock")["rows"][2][4]["value"] += 0.001
    assert outcomes(st) == {"formulas": True, "values": False, "formats": True}
    named(st, "Stock")["rows"][2][4]["value"] -= 0.00095
    assert outcomes(st)["values"]
    named(st, "Stock")["rows"][2][4]["value"] = None
    assert not outcomes(st)["values"]


def test_missing_cells_fail_all_three():
    assert outcomes(state()) == {"formulas": False, "values": False, "formats": False}
    st = solved()
    named(st, "Stock")["rows"].pop()
    assert outcomes(st) == {"formulas": False, "values": False, "formats": False}


def test_formula_column_needs_workbook_and_sheet():
    assert run("calc.formula_column", solved(), **{**PARAMS, "sheet": "Missing"}) == []
    st = solved()
    st["uno"]["documents"] = []
    assert run("calc.formula_column", st, **PARAMS) == []


def test_malformed_cells_are_errors():
    st = solved()
    del named(st, "Stock")["rows"][1][4]["formula"]
    with pytest.raises(KeyError):
        outcomes(st)
    st = solved()
    named(st, "Stock")["rows"][1][4] = "text"
    with pytest.raises(TypeError):
        outcomes(st)
    with pytest.raises(TypeError):
        outcomes(solved(number_format=7))
    with pytest.raises(KeyError):
        outcomes(solved(), number_format={"currency": "XXX", "decimals": 2})
