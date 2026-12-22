"""Token comparison of a TypeScript file with its initial text."""
import pytest

import duplexcua.scoring.checks.code_typescript  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.code_typescript import tokens
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
ORIGINAL = "function add(a:number){return a+1;}\nconst t='add';\nfunction other(){const add=2;return add;}\nadd(3);\n"
SPEC = [{"fn": "code.function_renamed",
         "params": {"name": "n", "path": "m.ts", "old_name": "add", "new_name": "sum"}}]
RENAMED = ("function sum(a: number) {\n  return a + 1;\n}\nconst t = \"add\";\n"
           "function other() {\n  const add = 2;\n  return add;\n}\nsum(3);\n")


def renamed(text, original=ORIGINAL):
    state = {"workspace_files": {"m.ts": {"text": text}}, "initial": {"workspace_files": {"m.ts": {"text": original}}}}
    ((name, ok),) = [(c["name"], c["ok"]) for c in RUNNER.run("x", state, SPEC, "")["checks"]]
    assert name == "n"
    return ok


def test_tokens():
    assert tokens("a=>b // c\n'x' \"y\" 1.5 !== /* z */") == [
        "a", "=>", "b", "// c", ("string", "x"), ("string", "y"), "1.5", "!==", "/* z */"]
    assert tokens("f ( 1 )") == tokens("f(1)") and tokens("'a'") == tokens('"a"')


def test_reformatted_rename_is_accepted():
    assert renamed(RENAMED)
    assert renamed(RENAMED.replace("\n", "\r\n"))


def test_other_changes_are_not():
    assert not renamed(ORIGINAL)
    assert not renamed(RENAMED.replace('"add"', '"sum"'))
    assert not renamed(RENAMED.replace("const add = 2;\n  return add;", "const sum = 2;\n  return sum;"))
    assert not renamed(RENAMED.replace("sum(3)", "add(3)"))
    assert not renamed(RENAMED + "// note\n")
    assert not renamed(RENAMED.replace("a + 1", "a + 2"))


def test_missing_initial_text_fails_and_unreadable_one_raises():
    assert not renamed("", original="")
    state = {"workspace_files": {"m.ts": {"text": RENAMED}}}
    assert RUNNER.run("x", state, SPEC, "")["checks"] == [{"name": "n", "ok": False}]
    with pytest.raises(TypeError):
        renamed(RENAMED, original=None)
    state["initial"] = {"workspace_files": {"m.ts": None}}
    with pytest.raises(AttributeError):
        RUNNER.run("x", state, SPEC, "")
