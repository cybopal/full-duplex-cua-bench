"""Chart checks."""
import pytest

from duplexcua.scoring.checks.calc_charts import rectangles_overlap
from tests.scoring.calc_support import named, run, state

PARAMS = {"sheet": "Stock", "diagram_type": "BarDiagram", "title": "Stock Prices", "source_range": "A1:B4",
          "categories": ["Bolt", "Plank", "Nail"], "series_labels": ["Price"], "series_values": [2.5, 9.0, 0.1],
          "data_bounds": "table_bounds", "type_check": "is_column", "title_check": "titled",
          "source_check": "from_table", "series_check": "plots_prices", "placement_check": "beside_table"}
NAMES = ["single_chart_on_sheet", "is_column", "titled", "from_table", "plots_prices", "beside_table"]


def charted(**edit):
    st = state()
    sheet = named(st, "Stock")
    sheet["table_bounds"] = {"x": 0, "y": 0, "w": 800, "h": 200}
    sheet["charts"] = [{"diagram_type": "com.example.BarDiagram", "vertical": False, "title": "Stock Prices",
                        "ranges": [[0, 0, 0, 1, 3]], "categories": ["Bolt", "Plank", "Nail"],
                        "series_labels": ["Price"], "series_data": [[2.5], [9.0], [0.1]],
                        "bounds": {"x": 0, "y": 300, "w": 900, "h": 500}, **edit}]
    return st


def outcomes(st, **params):
    found = run("calc.chart", st, **{**PARAMS, **params})
    assert [name for name, _ in found] == NAMES
    return {name for name, ok in found if not ok}


def test_solved_chart():
    assert outcomes(charted()) == set()


def test_no_chart_fails_every_check():
    assert outcomes(state()) == set(NAMES)


def test_two_charts_fail_the_count_only():
    st = charted()
    named(st, "Stock")["charts"].append({"title": "Other"})
    assert outcomes(st) == {"single_chart_on_sheet"}


@pytest.mark.parametrize("edit", [{"vertical": True}, {"vertical": None}, {"vertical": 0},
                                  {"diagram_type": "com.example.LineDiagram"}])
def test_type(edit):
    assert outcomes(charted(**edit)) == {"is_column"}


def test_title_in_the_text_tier():
    for title in ("stock prices", " Stock  Prices ", "Stock Prices.", "StockPrices"):
        assert outcomes(charted(title=title)) == set(), title
    for title in ("Stock Price", "Stock Prices 2", "", "Prices Stock"):
        assert outcomes(charted(title=title)) == {"titled"}, title


def test_source_range():
    assert outcomes(charted(ranges=[[0, 0, 1, 1, 3], [5, 0, 0, 1, 3]])) == set()
    for ranges in ([[0, 0, 0, 1, 4]], [[0, 1, 0, 1, 3]], [], None):
        assert outcomes(charted(ranges=ranges)) == {"from_table"}


@pytest.mark.parametrize("edit", [{"categories": ["Bolt", "Plank"]}, {"categories": None}, {"series_labels": ["price"]},
                                  {"series_labels": ["Price", "Count"]}, {"series_data": [[2.5], [9.0]]},
                                  {"series_data": [[2.5], [9.0], [0.2]]},
                                  {"series_data": [[2.5, 1], [9.0, 1], [0.1, 1]]},
                                  {"series_data": None}])
def test_series(edit):
    assert outcomes(charted(**edit)) == {"plots_prices"}


def test_series_values_within_tolerance():
    assert outcomes(charted(series_data=[[2.50005], ["9"], [0.1]])) == set()


def test_placement():
    assert outcomes(charted(bounds={"x": 800, "y": 0, "w": 10, "h": 10})) == set()
    assert outcomes(charted(bounds={"x": 799, "y": 199, "w": 10, "h": 10})) == {"beside_table"}
    assert outcomes(charted(bounds=None)) == {"beside_table"}
    st = charted()
    del named(st, "Stock")["table_bounds"]
    assert outcomes(st) == {"beside_table"}
    assert rectangles_overlap({"x": 0, "y": 0, "w": 2, "h": 2}, {"x": 1, "y": 1, "w": 2, "h": 2})
    assert not rectangles_overlap({"x": 0, "y": 0, "w": 2, "h": 2}, {"x": 0, "y": 2, "w": 2, "h": 2})


def test_gates_and_errors():
    assert run("calc.chart", charted(), **{**PARAMS, "sheet": "Missing"}) == []
    assert run("calc.chart", state(url=""), **PARAMS) == []
    with pytest.raises(AttributeError):
        outcomes(charted(title=None))
    with pytest.raises(KeyError):
        outcomes(charted(bounds={"x": 1}))
    with pytest.raises(IndexError):
        outcomes(charted(ranges=[[0, 0]]))
    with pytest.raises(ValueError):
        outcomes(charted(series_data=[["a"], [9.0], [0.1]]))
    st = charted()
    named(st, "Stock")["charts"] = 5
    with pytest.raises(TypeError):
        run("calc.chart", st, **PARAMS)
