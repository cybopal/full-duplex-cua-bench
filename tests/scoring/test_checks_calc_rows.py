"""Table records: kept, sorted, filtered, and the application's filter conditions."""
import pytest

from duplexcua.scoring.checks.calc_rows import filter_conditions, records
from tests.scoring.calc_support import document, holds, named, number, run, state, text

TABLE = {"sheet": "Stock", "rows": "A2:D4", "columns": ["text", "text", "number", "number"]}
EXPECTED = [["Nail", "Metal", 50, 0.1], ["Bolt", "Metal", 4, 2.5], ["Plank", "Wood", 2, 9]]


def rows(st):
    return named(st, "Stock")["rows"]


def filtered(value="Metal", native=True):
    """Sorted by price, with every record of another kind hidden."""
    st = state()
    body = sorted(rows(st)[1:], key=lambda row: -row[3]["value"])
    rows(st)[1:] = body
    named(st, "Stock")["row_hidden"] = [False] + [row[1]["string"] != value for row in body]
    if native:
        document(st)["database_range_details"] = {
            "Data": {"area": [0, 0, 0, 3, 3],
                     "filter_fields": [{"field": 1, "operator": "EQUAL", "string_value": value}]}}
    return st


def test_records_reads_texts_and_rounded_numbers():
    st = state()
    rows(st)[1][3]["value"] = 2.50000004
    assert records(named(st, "Stock"), TABLE) == [(1, ["Bolt", "Metal", 4.0, 2.5]), (2, ["Plank", "Wood", 2.0, 9.0]),
                                                  (3, ["Nail", "Metal", 50.0, 0.1])]


def test_rows_with_missing_or_non_numeric_cells_are_not_records():
    st = state()
    rows(st)[1][2]["type"] = "TEXT"
    rows(st)[2][0] = None
    assert [row for row, _ in records(named(st, "Stock"), TABLE)] == [3]
    rows(st).pop()
    assert records(named(st, "Stock"), TABLE) == []


def test_rows_kept_in_any_order():
    assert holds("calc.rows_kept", state(), **TABLE, expected_rows=EXPECTED, name="kept")
    assert holds("calc.rows_kept", filtered(), **TABLE, expected_rows=EXPECTED, name="kept")
    st = state()
    rows(st)[1][3]["value"] = 2.6
    assert not holds("calc.rows_kept", st, **TABLE, expected_rows=EXPECTED, name="kept")
    st = state()
    rows(st)[3][2]["type"] = "TEXT"
    assert not holds("calc.rows_kept", st, **TABLE, expected_rows=EXPECTED, name="kept")
    st = state()
    rows(st)[2] = rows(st)[1]
    assert not holds("calc.rows_kept", st, **TABLE, expected_rows=EXPECTED, name="kept")


def test_rows_sorted_descending():
    params = {**TABLE, "sort_column": "D", "name": "sorted"}
    assert holds("calc.rows_sorted", filtered(), **params)
    assert not holds("calc.rows_sorted", state(), **params)
    assert holds("calc.rows_sorted", state(), **{**params, "sort_column": "C", "rows": "A2:D3"})
    st = filtered()
    rows(st)[2][3] = number(9)
    assert holds("calc.rows_sorted", st, **params)
    rows(st)[3][0] = None
    assert not holds("calc.rows_sorted", st, **params)


def test_rows_filtered():
    params = {**TABLE, "filter_column": "B", "filter_value": "Metal", "name": "filtered"}
    assert holds("calc.rows_filtered", filtered(), **params)
    assert not holds("calc.rows_filtered", state(), **params)
    assert not holds("calc.rows_filtered", filtered("Wood"), **params)
    st = filtered()
    named(st, "Stock")["row_hidden"][2] = True
    assert not holds("calc.rows_filtered", st, **params)
    st = filtered()
    named(st, "Stock")["row_hidden"] = [False, True, True, True]
    assert not holds("calc.rows_filtered", st, **params)
    st = filtered()
    named(st, "Stock")["row_hidden"] = named(st, "Stock")["row_hidden"][:1]
    assert not holds("calc.rows_filtered", st, **params)


def test_filter_needs_a_visible_and_a_hidden_record():
    params = {**TABLE, "filter_column": "B", "filter_value": "Metal", "name": "filtered"}
    st = filtered()
    for row in rows(st)[1:]:
        row[1] = text("Metal")
    named(st, "Stock")["row_hidden"] = [False] * 4
    assert not holds("calc.rows_filtered", st, **params)
    assert not holds("calc.rows_filtered", filtered("Stone"), **params)


def test_row_functions_need_workbook_and_sheet_and_raise_on_malformed_rows():
    for fn, more in (("calc.rows_kept", {"expected_rows": EXPECTED}), ("calc.rows_sorted", {"sort_column": "D"}),
                     ("calc.rows_filtered", {"filter_column": "B", "filter_value": "Metal"})):
        assert run(fn, state(), **{**TABLE, "sheet": "Missing"}, name="n", **more) == []
        assert run(fn, state(url=""), **TABLE, name="n", **more) == []
        st = state()
        del rows(st)[1][2]["type"]
        with pytest.raises(KeyError):
            run(fn, st, **TABLE, name="n", **more)
    st = filtered()
    named(st, "Stock")["row_hidden"] = {"a": True, "b": True, "c": True, "d": True}
    with pytest.raises(KeyError):
        run("calc.rows_filtered", st, **TABLE, filter_column="B", filter_value="Metal", name="n")
    st = state()
    rows(st)[1][0]["string"] = None
    with pytest.raises(TypeError):
        run("calc.rows_kept", st, **TABLE, expected_rows=EXPECTED, name="n")


def condition(st=None, **params):
    return holds("calc.filter_condition", st or filtered(), sheet="Stock", filter_column="B", filter_value="Metal",
                 name="native", **params)


def field(st):
    return document(st)["database_range_details"]["Data"]["filter_fields"][0]


def test_filter_condition_of_a_database_range():
    assert condition()
    assert not condition(filtered(native=False)) and not condition(filtered("Wood"))
    for operator, ok in (("2", True), ("1", True), ("equal", True), (2, True), ("NOT_EQUAL", False), ("0", False)):
        st = filtered()
        field(st)["operator"] = operator
        assert condition(st) is ok
    st = filtered()
    field(st)["string_value"] = " Metal "
    assert condition(st)
    field(st)["string_value"] = "metal"
    assert not condition(st)


def test_filter_column_counts_from_the_filtered_area():
    st = filtered()
    field(st)["field"] = 0
    assert not condition(st)
    document(st)["database_range_details"]["Data"]["area"] = [0, 1, 0, 3, 3]
    assert condition(st)
    field(st)["start_col"] = 4
    assert not condition(st)


def test_filters_of_other_sheets_do_not_count():
    st = filtered()
    document(st)["database_range_details"]["Data"]["area"] = [1, 0, 0, 3, 3]
    assert not condition(st)
    named(st, "Stock")["index"] = 1
    assert condition(st)
    st = filtered()
    document(st)["database_range_details"]["Data"]["area"] = [5, 0]
    assert condition(st)


def test_filter_condition_of_the_sheet_itself():
    st = filtered(native=False)
    document(st)["sheet_filters"] = {"Stock": [{"field": 1, "operator": "EQUAL", "string_value": "Metal"}]}
    assert condition(st)
    assert filter_conditions(document(st), "Stock")[0]["source"] == "sheet:Stock"
    document(st)["sheet_filters"] = {"Keep": [{"field": 1, "operator": "EQUAL", "string_value": "Metal"}]}
    assert not condition(st)
    document(st)["sheet_filters"] = {"Stock": [{"field": 0, "operator": "EQUAL", "string_value": "Metal",
                                                "area": [0, 1, 0, 3, 3]}]}
    assert condition(st)


def test_filter_condition_gates_and_errors():
    assert run("calc.filter_condition", filtered(), sheet="Missing", filter_column="B", filter_value="Metal",
               name="native") == []
    st = filtered()
    field(st)["field"] = "one"
    with pytest.raises(ValueError):
        condition(st)
    st = filtered()
    document(st)["database_range_details"]["Data"]["filter_fields"] = ["x"]
    with pytest.raises(TypeError):
        condition(st)
