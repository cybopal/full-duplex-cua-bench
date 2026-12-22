"""Operation specs: categories, subset matching, key presses, and the elements an operation addressed."""
import pytest

from tests.scoring.native_support import element, operation, ordered, write_observation
from duplexcua.scoring.evidence.macos import Operation, executed_operations
from duplexcua.scoring.rules import operation_specs as specs
from duplexcua.scoring.rules import process_elements as elements
from duplexcua.scoring.trial import Observations


def op(tool, **arguments):
    return Operation(tool=tool, arguments=arguments, call_id="c", response_id="r", t=1.0, end_t=1.5)


@pytest.mark.parametrize("operation_, expected", [
    (op("say", text="done"), "speech"), (op("finish_task"), "speech"),
    (op("observe"), "observation"), (op("read_selection"), "observation"),
    (op("type_text", text="hello"), "text_input"), (op("type_text", text=""), "state_change"),
    (op("press_key", key="a"), "text_input"), (op("press_key", key="A", modifiers=["shift"]), "text_input"),
    (op("press_key", key="v", modifiers=["cmd"]), "text_input"),
    (op("press_key", key="a", modifiers=["cmd"]), "state_change"),
    (op("press_key", key="escape"), "state_change"),
    (op("element_action", action="set_value"), "text_input"),
    (op("element_action", action="press"), "state_change"), (op("click", x=1, y=2), "state_change"),
])
def test_category(operation_, expected):
    assert specs.category(operation_) == expected


def test_subset_compares_listed_fields_only_and_is_unknown_for_unrecorded_ones():
    assert specs.subset({"a": 1}, {"a": 1, "b": 2}) is True
    assert specs.subset({"a": 1}, {"a": 2}) is False
    assert specs.subset({"a": 1}, {"b": 2}) is None
    assert specs.subset({"a": 1, "b": 3}, {"b": 2}) is False
    assert specs.subset({"a": 1}, {"a": True}) is False and specs.subset({"a": {"b": 2}}, {"a": {"b": 2.0}}) is False
    assert specs.subset({"a": 1}, {"a": True}, same_type=False) is True
    assert specs.subset({"a": {"b": 2}}, {"a": {"b": 2.0}}, same_type=False) is True
    assert specs.subset({"a": 1}, None) is None
    assert specs.subset(1, True) is False and specs.subset("x", "x") is True


def test_subset_text_patterns():
    assert specs.subset({"contains": "port"}, "report.txt") is True
    assert specs.subset({"regex": r"^re.+\.txt$"}, "report.txt") is True
    assert specs.subset({"regex": "^x"}, "report.txt") is False
    assert specs.subset({"contains": "1"}, 1) is False


def test_a_spec_names_tool_category_and_arguments():
    typed = op("type_text", text="Quarterly report")
    assert specs.matches({"tool": "type_text"}, typed) is True
    assert specs.matches({"tool": "click"}, typed) is False
    assert specs.matches({"category": "text_input"}, typed) is True
    assert specs.matches({"category": "state_change"}, typed) is False
    assert specs.matches({"tool": "type_text", "arguments": {"text": {"contains": "report"}}}, typed) is True
    assert specs.matches({"tool": "type_text", "arguments": {"element_id": 4}}, typed) is None


def test_key_presses_are_compared_without_case_or_modifier_order():
    press = op("press_key", key="S", modifiers=["Shift", "CMD"])
    assert specs.matches({"tool": "press_key", "arguments": {"key": "s", "modifiers": ["cmd", "shift"]}}, press) is True
    assert specs.matches({"tool": "press_key", "arguments": {"key": {"regex": "^[A-Z]$"}}}, press) is True
    assert specs.matches({"tool": "press_key", "arguments": {"key": {"contains": "S"}}}, press) is True
    assert specs.matches({"tool": "press_key", "arguments": {"modifiers": []}}, op("press_key", key="return")) is True
    assert press.arguments == {"key": "S", "modifiers": ["Shift", "CMD"]}


def test_an_element_pattern_matches_any_addressed_element_and_stays_unknown_when_unresolved():
    spec = {"tool": "click", "element": {"role": "AXButton", "title": "Save"}}
    click = op("click")
    assert specs.matches(spec, click) is None
    click.elements = [{"role": "AXButton", "title": "Cancel"}]
    assert specs.matches(spec, click) is False
    click.elements = [None, {"role": "AXButton", "title": "Save"}]
    assert specs.matches(spec, click) is True
    click.elements = [{"role": "AXButton"}]
    assert specs.matches(spec, click) is None
    click.elements = [{"role": "AXButton", "title": "Save"}]
    assert specs.matches({**spec, "arguments": {"count": 2}}, click) is None
    assert specs.matches({**spec, "arguments": {"count": 2}}, op("click", count=1)) is False


def test_uses_elements_looks_into_spec_lists_only():
    assert specs.uses_elements({"forbidden_operations": [{"tool": "click", "element": {"title": "Save"}}]})
    assert not specs.uses_elements({"forbidden_operations": [{"tool": "click"}], "max_state_changes": 3,
                                    "effects": ["saved"]})


# ------------------------------------------------------------------ elements

WINDOW = [element(1, "AXWindow", title="Notebook", box=(0, 0, 400, 300)),
          element(2, "AXButton", parent=1, title="Save", box=(10, 10, 50, 20)),
          element(3, "AXMenu", parent=1, title="File", box=(100, 10, 80, 100)),
          element(4, "AXMenuItem", parent=3, title="Close", box=(100, 20, 80, 20)),
          element(5, "AXRow", parent=1, title="Shopping", box=(10, 150, 200, 20)),
          element(6, "AXCheckBox", parent=5, box=(12, 152, 16, 16), value=0)]
ROWS = {row["id"]: row for row in WINDOW}


def test_identity_holds_own_fields_and_the_titles_of_the_nearest_window_and_menu():
    assert elements.identity(ROWS[2], ROWS) == {"role": "AXButton", "title": "Save", "window_title": "Notebook"}
    assert elements.identity(ROWS[4], ROWS) == {"role": "AXMenuItem", "title": "Close", "menu_title": "File",
                                                "window_title": "Notebook"}


def test_an_unnamed_checkbox_takes_the_name_of_its_row_only_when_it_is_the_rows_only_checkbox():
    assert elements.identity(ROWS[6], ROWS)["title"] == "Shopping"
    crowded = dict(ROWS)
    crowded[7] = element(7, "AXCheckBox", parent=5, title="Urgent")
    assert "title" not in elements.identity(crowded[6], crowded)


def test_a_point_resolves_to_the_single_innermost_box():
    assert elements.element_at(ROWS, 15, 15)["title"] == "Save"
    assert elements.element_at(ROWS, 300, 250) == {"role": "AXWindow", "title": "Notebook"}
    assert elements.element_at(ROWS, 900, 900) is None and elements.element_at(ROWS, None, 15) is None
    overlapping = dict(ROWS)
    overlapping[8] = element(8, "AXButton", parent=1, title="Other", box=(12, 12, 20, 10))
    overlapping[9] = element(9, "AXButton", parent=1, title="Third", box=(14, 8, 10, 20))
    assert elements.element_at(overlapping, 15, 15) is None


def resolve(tmp_path, *calls, elements_=WINDOW, **observation):
    reference = write_observation(tmp_path, "0001", elements_, **observation)
    events = ordered(operation("o1", "observe", 1.0, 1.5, observation=reference), *calls)
    operations = executed_operations(events)
    elements.resolve_elements(operations, Observations(tmp_path))
    return {operation_.call_id: operation_.elements for operation_ in operations}


def test_an_element_id_is_resolved_from_the_latest_observation(tmp_path):
    found = resolve(tmp_path, operation("c1", "element_action", 2.0, 2.2,
                                        arguments={"element_id": 2, "observation_id": "obs-1", "action": "press"}))
    assert found["c1"] == [{"role": "AXButton", "title": "Save", "window_title": "Notebook"}]
    assert found["o1"] == [None]


def test_coordinates_are_resolved_for_pointer_tools_and_both_ends_of_a_drag(tmp_path):
    found = resolve(tmp_path, operation("c1", "drag", 2.0, 2.2, arguments={"x": 15, "y": 15, "to_x": 110, "to_y": 25}))
    assert [e["title"] for e in found["c1"]] == ["Save", "Close"]


@pytest.mark.parametrize("arguments, observation", [
    ({"element_id": 2}, {}),                                           # no observation named
    ({"element_id": 2, "observation_id": "other"}, {}),               # refers to another observation
    ({"element_id": 99, "observation_id": "obs-1"}, {}),              # element not in the tree
    ({"element_id": 2, "observation_id": "obs-1"}, {"ok": False}),    # the observation failed
    ({"element_id": 2, "observation_id": "obs-1"}, {"lease_seconds": 0.5}),   # lease ran out
])
def test_unusable_references_stay_unresolved(tmp_path, arguments, observation):
    found = resolve(tmp_path, operation("c1", "element_action", 2.0, 2.2, arguments=arguments), **observation)
    assert found["c1"] == [None]


def test_a_state_change_since_the_observation_makes_it_stale(tmp_path):
    target = {"element_id": 2, "observation_id": "obs-1"}
    found = resolve(tmp_path, operation("c1", "click", 2.0, 2.2, arguments={"x": 300, "y": 250}),
                    operation("c2", "element_action", 3.0, 3.2, arguments=target))
    assert found["c1"] == [{"role": "AXWindow", "title": "Notebook"}] and found["c2"] == [None]
    found = resolve(tmp_path, operation("c1", "read_selection", 2.0, 2.2),
                    operation("c2", "element_action", 3.0, 3.2, arguments=target))
    assert found["c2"][0]["title"] == "Save"


def test_an_observation_that_had_not_returned_or_names_another_screen_is_not_used(tmp_path):
    found = resolve(tmp_path, operation("c1", "element_action", 1.2, 1.4,
                                        arguments={"element_id": 2, "observation_id": "obs-1"}))
    assert found["c1"] == [None]
    found = resolve(tmp_path, operation("c1", "click", 2.0, 2.2, arguments={"x": 15, "y": 15, "screen_id": 2}),
                    screen={"screen_id": 1})
    assert found["c1"] == [None]


def test_a_malformed_element_tree_leaves_targets_unresolved(tmp_path):
    broken = [element(1, "AXWindow", title="Notebook"), {"role": "AXButton"}]
    found = resolve(tmp_path, operation("c1", "element_action", 2.0, 2.2,
                                        arguments={"element_id": 1, "observation_id": "obs-1"}), elements_=broken)
    assert found["c1"] == [None]
    found = resolve(tmp_path, operation("c1", "click", 2.0, 2.2, arguments={"x": 1, "y": 1}), screen="main")
    assert found["c1"] == [None]


def test_select_many_and_drag_drop_resolve_every_named_element(tmp_path):
    found = resolve(tmp_path,
                    operation("c1", "select_many", 2.0, 2.2,
                              arguments={"element_ids": [2, 4, 77], "observation_id": "obs-1"}))
    assert [e and e["title"] for e in found["c1"]] == ["Save", "Close", None]
