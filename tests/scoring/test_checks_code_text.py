"""Checks on the saved text of one project file."""
import pytest

import duplexcua.scoring.checks.code_text  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()


def ok(fn, text, **params):
    state = {"workspace_files": {"f.ts": {"text": text}}}
    spec = [{"fn": fn, "params": {"name": "n", "path": "f.ts", **params}}]
    ((name, held),) = [(c["name"], c["ok"]) for c in RUNNER.run("x", state, spec, "")["checks"]]
    assert name == "n"
    return held


def test_text_equals_one_alternative_with_at_most_one_final_line_break():
    alternatives = ["a = 'x';\nb", 'a = "x";\nb']
    assert ok("code.text_equals", "a = 'x';\nb", alternatives=alternatives)
    assert ok("code.text_equals", 'a = "x";\r\nb\r\n', alternatives=alternatives)
    assert not ok("code.text_equals", "a = 'x';\nb\n\n", alternatives=alternatives)
    assert not ok("code.text_equals", "a = 'x';\nb ", alternatives=alternatives)
    assert not ok("code.text_equals", "", alternatives=alternatives)


def test_text_lines_rules():
    lines = [{"equals": "// top"}, {"pattern": r"^//\s*x = 1;$"}, {"equals": "end"}]
    assert ok("code.text_lines", "// top\n// x = 1;\nend\n", lines=lines)
    assert ok("code.text_lines", "// top\r\n//x = 1;\r\nend", lines=lines)
    assert not ok("code.text_lines", "// top\nx = 1;\nend\n", lines=lines)
    assert not ok("code.text_lines", "// top \n// x = 1;\nend\n", lines=lines)
    assert not ok("code.text_lines", "// top\n// x = 1;\nend\nmore\n", lines=lines)
    assert not ok("code.text_lines", "// top\n// x = 1;\n", lines=lines)
    assert not ok("code.text_lines", "// top\n// x = 1; \nend\n", lines=lines)


def test_text_matches_the_whole_text():
    pattern = r"v = (['\"])1\1;\n?"
    assert ok("code.text_matches", "v = '1';", pattern=pattern)
    assert ok("code.text_matches", 'v = "1";\r\n', pattern=pattern)
    assert not ok("code.text_matches", "v = '1\";", pattern=pattern)
    assert not ok("code.text_matches", "v = '1';\n\n", pattern=pattern)
    assert not ok("code.text_matches", " v = '1';", pattern=pattern)


def test_text_patterns_each_kind_of_condition():
    text = "function go() {}\ngo(); go();\nlabel = 'old';\n"
    assert ok("code.text_patterns", text, search=[r"function\s+go\s*\("], absent=[r"function\s+old"],
              counts=[{"pattern": r"\bgo\b", "count": 3}], contains=[["'old'", '"old"'], ["label = "]])
    assert not ok("code.text_patterns", text, search=[r"function\s+run"])
    assert not ok("code.text_patterns", text, absent=[r"function\s+go"])
    assert not ok("code.text_patterns", text, counts=[{"pattern": r"\bgo\b", "count": 2}])
    assert not ok("code.text_patterns", text, contains=[["'old'"], ["'new'", '"new"']])
    assert ok("code.text_patterns", text)


def test_a_missing_file_is_an_empty_text_and_an_unreadable_one_raises():
    spec = [{"fn": "code.text_matches", "params": {"name": "n", "path": "f.ts", "pattern": "x?"}}]
    assert RUNNER.run("x", {}, spec, "")["passed"] is True
    with pytest.raises(AttributeError):
        RUNNER.run("x", {"workspace_files": {"f.ts": {"text": 3}}}, spec, "")
    with pytest.raises(AttributeError):
        RUNNER.run("x", {"workspace_files": {"f.ts": "text"}}, spec, "")
