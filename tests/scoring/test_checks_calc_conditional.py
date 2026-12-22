"""Conditional formats that highlight values above a threshold."""
import pytest

from duplexcua.scoring.checks.calc_conditional import compared_cell, is_light_red
from tests.scoring.calc_support import document, holds, named, run, state

PARAMS = {"sheet": "Stock", "cells": "C2:C4", "threshold": 40, "fill": "light_red", "name": "highlighted"}
PINK = 0xFFC7CE


def test_light_reds():
    assert all(is_light_red(c) for c in (PINK, 0xFFCCCC, 0xFF8080, 0xFFE4E1, 0xF4CCCC))
    assert not any(is_light_red(c) for c in (0xFF0000, 0xFFA500, 0xFFFFFF, 0xD9D2E9, 0x808080, -1, None, True,
                                             "16762830", 0x1FFC7CE, 16762830.0))


@pytest.mark.parametrize("formula", ["C2>40", "=C2>40", "$C2 > 40", "40<C2", "C2>39+1", "C2*2>80", "C2/2>20",
                                     "C2-40>0", "0<C2-40", "-C2<-40", "(C2)>(40)", "c2>40.0", "Stock.C2>40",
                                     "$Stock.$C2>40", "'Stock'.C2>40", "2*C2-C2>40"])
def test_formulas_proved_to_mean_greater_than_the_threshold(formula):
    assert compared_cell(formula, "Stock", "C", 40) == (2, False)


@pytest.mark.parametrize("formula", ["C2>=40", "C2<40", "C2>41", "D2>40", "Keep.C2>40", "C2+C3>40", "C2*C2>40",
                                     "AND(C2>40)", "C2>40>1", "40", "C2", "", "C2>40/0", "C2>(40", "C2>C2",
                                     "C2 > 4 0", "C2>4e1", "C2>'40'", "not C2>40", None, 12])
def test_formulas_that_prove_nothing(formula):
    assert compared_cell(formula, "Stock", "C", 40) is None


def test_absolute_rows_are_reported():
    assert compared_cell("C$7>40", "Stock", "C", 40) == (7, True)
    assert compared_cell("$C$7>40", "Stock", "C", 40) == (7, True)
    assert compared_cell("C7>C$7-C7+40", "Stock", "C", 40) is None


def formatted(areas=None, operator=2, formula="40", color=PINK, entries=None):
    st = state()
    document(st)["cell_styles"] = {"Alert": {"back_color": color}}
    entry = {"operator": operator, "formula1": formula, "style_name": "Alert"}
    named(st, "Stock")["conditional_formats"] = [
        {"range_addrs": [[0, 2, 1, 2, 3]] if areas is None else areas,
         "entries": [entry] if entries is None else entries}]
    return st


def highlighted(st, **params):
    return holds("calc.conditional_format", st, **{**PARAMS, **params})


def test_cell_value_condition():
    assert highlighted(formatted())
    assert highlighted(formatted(formula="=40")) and highlighted(formatted(formula="39+1"))
    assert highlighted(formatted(formula="C2*0+40"))
    assert not highlighted(formatted(formula="41")) and not highlighted(formatted(formula="C3*0+40"))
    assert not highlighted(formatted(operator=4)) and not highlighted(formatted(operator="2"))
    assert not highlighted(state())


def test_formula_condition_follows_each_row():
    assert highlighted(formatted(operator=9, formula="C2>40"))
    assert highlighted(formatted(operator=9, formula="40<$C2"))
    assert not highlighted(formatted(operator=9, formula="C3>40"))
    assert not highlighted(formatted(operator=9, formula="C$2>40"))
    assert not highlighted(formatted(operator=9, formula="C2>=40"))
    # The formula is written for the first cell of the first area.
    assert highlighted(formatted([[0, 2, 2, 2, 3], [0, 2, 1, 2, 1]], operator=9, formula="C3>40"))
    assert not highlighted(formatted([[0, 2, 2, 2, 3], [0, 2, 1, 2, 1]], operator=9, formula="C2>40"))
    assert highlighted(formatted([[0, 2, 1, 2, 1]], operator=9, formula="C$2>40"), cells="C2")


def test_areas_must_cover_the_cells_exactly_once():
    assert highlighted(formatted([[0, 2, 1, 2, 2], [0, 2, 3, 2, 3]]))
    for areas in ([[0, 2, 1, 2, 2]], [[0, 2, 1, 2, 4]], [[0, 2, 0, 2, 3]], [[0, 2, 1, 2, 2], [0, 2, 2, 2, 3]],
                  [[0, 1, 1, 2, 3]], [[0, 2, 1, 3, 3]], [[1, 2, 1, 2, 3]], [[0, 2, 1, 2]], [], [[0, 2, 3, 2, 1]]):
        assert not highlighted(formatted(areas)), areas


def test_two_formats_may_share_the_cells_but_each_needs_one_condition_and_the_fill():
    st = formatted([[0, 2, 1, 2, 1]])
    named(st, "Stock")["conditional_formats"].append(
        {"range_addrs": [[0, 2, 2, 2, 3]], "entries": [{"operator": 9, "formula1": "C3>40", "style_name": "Alert"}]})
    assert highlighted(st)
    named(st, "Stock")["conditional_formats"][1]["entries"].append({"operator": 2, "formula1": "40"})
    assert not highlighted(st)
    assert not highlighted(formatted(entries=[]))
    assert not highlighted(formatted(color=0xFFA500)) and not highlighted(formatted(color=None))
    st = formatted()
    document(st)["cell_styles"] = {}
    assert not highlighted(st)


def test_sheet_position_counts():
    st = formatted()
    document(st)["sheets"].reverse()
    assert not highlighted(st)
    named(st, "Stock")["conditional_formats"][0]["range_addrs"] = [[1, 2, 1, 2, 3]]
    assert highlighted(st)


def test_gates_and_errors():
    assert run("calc.conditional_format", formatted(), **{**PARAMS, "sheet": "Missing"}) == []
    assert run("calc.conditional_format", state(url=""), **PARAMS) == []
    with pytest.raises(TypeError):
        highlighted(formatted([[0, 2, "1", 2, 3]]))
    with pytest.raises(IndexError):
        highlighted(formatted([[0, 2]]))
    st = formatted()
    named(st, "Stock")["conditional_formats"] = ["x"]
    with pytest.raises(AttributeError):
        highlighted(st)
    with pytest.raises(KeyError):
        highlighted(formatted(), fill="green")
