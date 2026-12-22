"""Pivot table checks."""
import pytest

from duplexcua.scoring.checks.calc_pivot import shown_sums
from tests.scoring.calc_support import document, empty, holds, named, number, run, sheet, state, text

SUMS = {"Metal": 15.0, "Wood": 18.0, "All": 33.0}
TABLE = {"new_sheet": "By Kind", "source_sheet": "Stock", "source_range": "A1:D4", "row_field": "Kind",
         "data_field": "Price", "functions": ["SUM", "AUTO"], "source_check": "reads_stock", "fields_check": "by_kind"}
SHOWN = {"new_sheet": "By Kind", "expected_region_sums": SUMS, "total_key": "All",
         "total_labels": ["Total", "Sum of all"], "name": "sums_shown"}


def pivoted(name="By Kind", total="Total Result", **edit):
    st = state()
    rows = [[text("Kind"), text("Sum - Price")], [text("Metal"), number(15)], [text("Wood"), number(18)],
            [text(total), number(33)]]
    pivot = {"source_range": [0, 0, 0, 3, 3], "output_range": [1, 0, 0, 1, 3],
             "fields": [{"name": "Name", "orientation": "HIDDEN"}, {"name": "Kind", "orientation": "ROW"},
                        {"name": "Price", "orientation": "DATA", "function": "SUM"}], **edit}
    document(st)["sheets"].insert(1, sheet(name, rows, pivots=[pivot]))
    return st


def summary(st):
    return document(st)["sheets"][1]


def table(st, **params):
    return dict(run("calc.pivot_table", st, **{**TABLE, **params}))


def test_solved_pivot_table():
    assert run("calc.pivot_table", pivoted(), **TABLE) == [
        ("native_pivot_table_exists", True), ("reads_stock", True), ("by_kind", True)]
    assert table(pivoted("by-kind"))["by_kind"]


def test_no_pivot_table_and_two():
    st = pivoted()
    summary(st)["pivots"] = []
    assert table(st) == {"native_pivot_table_exists": False, "reads_stock": False, "by_kind": False}
    st = pivoted()
    summary(st)["pivots"].append({})
    assert table(st) == {"native_pivot_table_exists": False, "reads_stock": True, "by_kind": True}


def test_source():
    for source in ([0, 0, 0, 3, 4], [2, 0, 0, 3, 3], None):
        assert not table(pivoted(source_range=source))["reads_stock"]
    st = pivoted()
    named(st, "Stock")["name"] = "Goods"
    assert not table(st)["reads_stock"]
    summary(st)["pivots"][0]["source_range"] = [-1, 0, 0, 3, 3]
    assert table(st)["reads_stock"]


def test_fields():
    def fields(*listed):
        return table(pivoted(fields=list(listed)))["by_kind"]
    kind, price = {"name": "Kind", "orientation": "ROW"}, {"name": "Price", "orientation": "DATA", "function": "SUM"}
    assert fields(kind, price) and fields(kind, {**price, "function": "AUTO"})
    assert not fields(kind, {**price, "function": "AVERAGE"}) and not fields({**kind, "orientation": "COLUMN"}, price)
    assert not fields(kind) and not fields(price) and not fields()
    assert not fields(kind, price, {"name": "Count", "orientation": "DATA", "function": "SUM"})
    assert not fields(kind, price, price)
    assert not table(pivoted(fields=None))["by_kind"]


def test_pivot_table_gates_and_errors():
    assert run("calc.pivot_table", state(), **TABLE) == []
    assert run("calc.pivot_table", pivoted("Other"), **TABLE) == []
    assert run("calc.pivot_table", state(url=""), **TABLE) == []
    with pytest.raises(KeyError):
        table(pivoted(fields=[{"orientation": "ROW"}]))
    st = pivoted()
    summary(st)["pivots"] = ["x"]
    with pytest.raises(AttributeError):
        table(st)


def shown(st, **params):
    return holds("calc.pivot_sums", st, **{**SHOWN, **params})


def test_sums_read_from_the_output_range():
    st = pivoted()
    assert shown_sums(summary(st), document(st)) == ({"Metal": 15.0, "Wood": 18.0, "Total Result": 33.0}, [])
    assert shown(st)


def test_labels_may_contain_more_and_totals_need_one_of_their_labels():
    assert shown(pivoted(total="Sum of all kinds")) and shown(pivoted(total="Grand Total"))
    assert not shown(pivoted(total="All")) and not shown(pivoted(total="total"))
    st = pivoted()
    summary(st)["rows"][1][0] = text(" Metal parts ")
    assert shown(st)
    summary(st)["rows"][1][0] = text("metal")
    assert not shown(st)


def test_sums_within_a_cent():
    st = pivoted()
    summary(st)["rows"][1][1]["value"] = 15.004
    assert shown(st)
    summary(st)["rows"][1][1]["value"] = 15.02
    assert not shown(st)
    st = pivoted()
    summary(st)["rows"][3][1]["value"] = 34
    assert not shown(st)
    st = pivoted()
    summary(st)["rows"][2][1]["type"] = "TEXT"
    assert not shown(st)


def test_nothing_but_the_table_on_the_sheet():
    st = pivoted()
    summary(st)["rows"].append([empty(), None])
    assert shown(st)
    summary(st)["rows"].append([text("note")])
    assert not shown(st)
    st = pivoted()
    summary(st)["rows"][0].append(empty(back_color=3))
    assert not shown(st)


def test_output_range_must_be_on_the_sheet_and_hold_the_sums():
    for output in ([0, 0, 0, 1, 3], [1, 0, 0, 1], None, [1, 0, 0, 0, 3], [1, 0, 0, 1, 2], [1, 1, 0, 2, 3]):
        assert not shown(pivoted(output_range=output)), output
    st = pivoted()
    summary(st)["pivots"] = []
    assert not shown(st)


def test_pivot_sums_gates_and_errors():
    assert run("calc.pivot_sums", state(), **SHOWN) == []
    st = pivoted()
    summary(st)["rows"][1][1]["value"] = "many"
    with pytest.raises(ValueError):
        shown(st)
    with pytest.raises(TypeError):
        shown(pivoted(output_range=[1, 0, 0, 1, "3"]))
    st = pivoted()
    summary(st)["rows"].append(["x"])
    with pytest.raises(AttributeError):
        shown(st)
