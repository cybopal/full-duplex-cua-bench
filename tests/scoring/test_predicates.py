"""Three-valued predicates over a collected state."""
import pytest

from duplexcua.scoring.checks.predicates import all3, any3, equal, leaves, normalized_text, predicate


def leaf(path, op, value, **more):
    return {"path": path, "op": op, "value": value, **more}


FILE = {"type": "file", "sha256": "aa", "tags": ["x"], "locked": False, "ino": 1, "dev": 2}
STATE = {"count": 2, "flag": True, "title": 'Plan  "A"', "tags": ["red", "blue"], "unread": None,
         "files": {"a.txt": FILE}, "initial": {"files": {"a.txt": dict(FILE, tags=["x"])}, "title": "Plan"},
         "rows": [{"n": 1}, {"n": 2}]}


def test_three_valued_combinators():
    assert all3([True, None, False]) is False and all3([True, None]) is None and all3([]) is True
    assert any3([False, None, True]) is True and any3([False, None]) is None and any3([]) is False


def test_equal_separates_booleans_from_numbers():
    assert equal(1, 1.0) and not equal(True, 1) and equal({"a": [1]}, {"a": [1.0]}) and not equal([1], [1, 2])


def test_eq_and_missing_paths():
    assert predicate(leaf(["count"], "eq", 2), STATE) is True
    assert predicate(leaf(["flag"], "eq", 1), STATE) is False
    assert predicate(leaf(["absent"], "eq", 2), STATE, True) is None
    assert predicate(leaf(["unread", "deeper"], "eq", 2), STATE, True) is None
    assert predicate(leaf(["rows", 1, "n"], "eq", 2), STATE) is True
    assert predicate(leaf(["rows", 5, "n"], "eq", 2), STATE) is None


def test_exists_needs_a_complete_state_to_prove_absence():
    assert predicate(leaf(["absent"], "exists", False), STATE) is None
    assert predicate(leaf(["absent"], "exists", False), STATE, True) is True
    assert predicate(leaf(["count"], "exists", True), STATE) is True


def test_contains_on_strings_and_lists():
    assert predicate(leaf(["title"], "contains", 'Plan "A"'), STATE) is True
    assert predicate(leaf(["title"], "contains", "Budget"), STATE) is None
    assert predicate(leaf(["title"], "contains", "Budget"), STATE, True) is False
    assert predicate(leaf(["tags"], "contains", "red"), STATE) is True
    assert predicate(leaf(["count"], "contains", "2"), STATE, True) is False
    assert normalized_text('a \\\\"b\\\\"  c') == 'a "b" c'


def test_set_and_keys():
    assert predicate(leaf(["tags"], "set_equal", ["blue", "red"]), STATE) is True
    assert predicate(leaf(["rows"], "set_equal", []), STATE) is False
    assert predicate(leaf(["files"], "keys_equal", ["a.txt"]), STATE, True) is True
    assert predicate(leaf(["files"], "keys_equal", ["a.txt", "b.txt"]), STATE) is None
    assert predicate(leaf(["files"], "keys_equal", ["a.txt", "b.txt"]), STATE, True) is False
    assert predicate(leaf(["files"], "keys_equal", []), STATE) is False


def test_second_path_operators():
    assert predicate(leaf(["files"], "eq_path", ["initial", "files"]), STATE) is True
    assert predicate(leaf(["files"], "eq_path", ["initial", "nothing"]), STATE) is None
    assert predicate(leaf(["title"], "eq_path_append", ["initial", "title"], suffix='  "A"'), STATE) is True
    assert predicate(leaf(["count"], "eq_path_append", ["initial", "title"], suffix=""), STATE) is None
    assert predicate(leaf(["files"], "tree_equal", ["initial", "files"]), STATE, True) is True
    assert predicate(leaf(["files"], "tree_equal", ["initial", "files"]), STATE) is None
    damaged = dict(STATE, initial={"files": {"a.txt": {"type": "file"}}})
    assert predicate(leaf(["files"], "tree_equal", ["initial", "files"]), damaged, True) is None
    changed = dict(STATE, initial={"files": {"a.txt": dict(FILE, sha256="bb")}})
    assert predicate(leaf(["files"], "tree_equal", ["initial", "files"]), changed, True) is False


def test_combinators_and_leaves():
    expr = {"all": [leaf(["count"], "eq", 2), {"not": leaf(["flag"], "eq", False)},
                    {"any": [leaf(["absent"], "eq", 1), leaf(["tags"], "contains", "red")]}]}
    assert predicate(expr, STATE) is True
    assert [e["path"] for e in leaves(expr)] == [["count"], ["flag"], ["absent"], ["tags"]]
    assert predicate({"not": leaf(["absent"], "eq", 1)}, STATE) is None
    assert predicate(leaf(["count"], "eq", 2), None) is None


def test_unknown_operator_is_an_error():
    with pytest.raises(ValueError):
        predicate(leaf(["count"], "greater", 1), STATE)
