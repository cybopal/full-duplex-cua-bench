"""Checks on the text of an edited note and on its exported copy."""
import pytest

from duplexcua.scoring.checks import notes_edits  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
ORIGINAL = "First point.\n\nSecond point."
APPENDED = {"note": "A/n.md", "expected_orig": ORIGINAL, "appended_lines": ["See you on Monday"],
            "original_body": "before_last_line_break"}
OUT = "/d/out-copy.md"


def run(fn, state, **params):
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state, [{"fn": fn, "params": params}], "")["checks"]}


def note(text, exported=None, path=OUT, initial=None):
    extra = {} if exported is None else {path: {"exists": True, "text": exported}}
    return {"vault_files": {"A/n.md": {"text": text}}, "extra_files": extra, "initial": {"extra_files": initial or {}}}


def appended(text, **params):
    return tuple(run("notes.lines_appended", note(text), **{**APPENDED, **params}).values())


def test_a_line_appended_after_the_original():
    assert appended(ORIGINAL + "\nSee you on Monday\n") == (True, True)
    assert appended(ORIGINAL + "\n\nsee you on  monday") == (True, True)
    assert appended(ORIGINAL + "\r\nSee you on Monday") == (True, True)


def test_a_line_that_is_not_the_appended_one():
    assert appended(ORIGINAL + "\nSee you on Monday.") == (True, False)
    assert appended(ORIGINAL + "\nSee you on Tuesday") == (True, False)
    assert appended(ORIGINAL + "\nSee you on Monday\nand more") == (False, False)
    assert appended(ORIGINAL) == (False, False)


def test_an_original_that_was_changed():
    assert appended(ORIGINAL.replace("\n\n", "\n") + "\nSee you on Monday") == (False, False)
    assert appended("First point!\n\nSecond point.\nSee you on Monday") == (False, False)
    assert appended("See you on Monday\n" + ORIGINAL) == (False, False)


def test_several_appended_lines_with_the_body_before_them():
    two = {"appended_lines": ["See you on Monday", "Bring a pen"], "original_body": "before_appended_lines"}
    assert appended(ORIGINAL + "\nSee you on Monday\nBring a pen\n", **two) == (True, True)
    assert appended(ORIGINAL + "\nBring a pen\nSee you on Monday\n", **two) == (True, False)
    assert appended(ORIGINAL + "\nSee you on Monday\n", **two) == (False, False)
    assert appended("Bring a pen", **two) == (False, False)
    assert appended(ORIGINAL + "\nSee you on Monday", original_body="before_appended_lines") == (True, True)


def test_the_two_rules_differ_on_a_note_of_one_line():
    one = {"expected_orig": "Only line", "appended_lines": ["x"]}
    assert appended("Only line", **one) == (True, False)
    assert appended("Only line", **one, original_body="before_appended_lines") == (False, False)
    with pytest.raises(ValueError):
        appended("Only line", original_body="other")


def exported(text, copy, **params):
    return tuple(run("notes.export_of_appended_note", note(text, copy, **params.pop("where", {})),
                     **{**APPENDED, "export_path": OUT, **params}).values())


def test_export_of_the_updated_note():
    text = ORIGINAL + "\nSee you on Monday\n"
    assert exported(text, text) == (True, True)
    assert exported(text, text.replace("\n", "\r\n") + "\n\n") == (True, True)
    assert exported(text, ORIGINAL) == (True, False)
    assert exported(text, None) == (False, False)
    assert exported(ORIGINAL + "\nSee you on Monday.", ORIGINAL + "\nSee you on Monday.") == (True, False)
    assert exported(text, text.replace("Monday\n", "Monday \n\n")) == (True, True)


def test_export_under_another_spelling_of_its_name():
    text = ORIGINAL + "\nSee you on Monday\n"
    assert exported(text, text, where={"path": "/d/Out Copy.md"}) == (True, True)
    literal = {"literal_separator_prefixes": ["out-copy."]}
    assert exported(text, text, where={"path": "/d/Out Copy.md"}, **literal) == (False, False)
    assert exported(text, text, where={"path": "/d/Out Copy.md", "initial": {"/d/Out Copy.md": {}}}) == (False, False)
    assert exported(text, text, where={"path": "/d/Out Copy.md"}, exact_path=True) == (False, False)


def test_export_with_the_same_lines():
    text = ORIGINAL + "\nSee you on Monday\n"
    joined = text.replace("Second point.\nSee", "Second point. \nSee")
    assert exported(text, joined) == (True, True) and exported(text, joined, same_lines=True) == (True, True)
    indented = " " + text
    assert exported(text, indented) == (True, True) and exported(text, indented, same_lines=True) == (True, False)


def test_unreadable_files_are_errors():
    with pytest.raises(AttributeError):
        run("notes.lines_appended", {"vault_files": {"A/n.md": {"text": ["x"]}}}, **APPENDED)
    with pytest.raises(AttributeError):
        run("notes.export_of_appended_note", {"initial": [1]}, **APPENDED, export_path=OUT)
    with pytest.raises(AttributeError):
        run("notes.export_with_body", {"extra_files": [OUT]}, expected_body="x", export_path=OUT)


def revised(text):
    occurrences = [{"name": "one_red", "text": "red", "count": 1}, {"name": "two_blue", "text": "blue", "count": 2}]
    return run("notes.body_revised", note(text), note="A/n.md", name="body", expected_body="red\n\nblue\n\nblue",
               occurrences=occurrences)


def test_body_revised():
    assert revised("red\n\nblue\n\nblue\n") == {"body": True, "one_red": True, "two_blue": True}
    assert revised("red\nblue\n\nblue") == {"body": False, "one_red": True, "two_blue": True}
    assert revised("red\n\nred\n\nblue") == {"body": False, "one_red": False, "two_blue": False}
    assert revised("Red\n\nblue\n\nblue") == {"body": False, "one_red": False, "two_blue": True}


def test_export_with_body():
    def checks(copy):
        params = {"expected_body": "red\n\nblue", "export_path": OUT}
        return tuple(run("notes.export_with_body", note("", copy), **params).values())
    assert checks("red\r\n\r\nblue\n") == (True, True)
    assert checks("red\nblue") == (True, False) and checks(None) == (False, False)


PREFIX = "Intro\n- [ ] Old item\n"
TASKS = {"note": "A/n.md", "original_prefix": PREFIX, "preserved_check": "kept", "count_check": "two_new", "count": 2,
         "tasks": [{"name": "done", "text": "Buy milk", "checked": True},
                   {"name": "open", "text": "Call Bo", "checked": False}]}


def tasks(tail, prefix="Intro\n- [ ] Old item", **params):
    return tuple(run("notes.tasks_appended", note(prefix + tail), **{**TASKS, **params}).values())


def test_tasks_appended_after_the_prefix():
    assert tasks("\n- [x] Buy milk\n- [ ] Call Bo\n") == (True, True, True, True)
    assert tasks("\n\n* [X]Buy milk\n\n+[ ] Call Bo") == (True, True, True, True)
    assert tasks("\n- [ ] Buy milk\n- [x] Call Bo\n") == (True, False, False, True)
    assert tasks("\n- [x] Buy milk.\n- [ ] call bo\n") == (True, False, False, True)
    assert tasks("\n- [x] Buy milk\n- [ ] Call Bo\n- [ ] More\n") == (True, True, True, False)


def test_tasks_without_the_prefix_do_not_count():
    assert tasks("\n- [x] Buy milk\n- [ ] Call Bo\n", prefix="Intro\n- [x] Old item") == (False, False, False, False)
    assert tasks("") == (False, False, False, False)
    assert tasks("\n", count=0) == (True, False, False, True)


def test_a_task_text_in_the_text_tier():
    rows = [{"name": "open", "text": "Call Bo", "checked": False, "tier": "text"}]
    assert tasks("\n- [ ] call  bo\n", tasks=rows, count=1) == (True, True, True)
    assert tasks("\n- [ ] Call Bo.\n", tasks=rows, count=1) == (True, False, True)
    assert tasks("\n- [x] Call Bo\n", tasks=rows, count=1) == (True, False, True)


def test_a_task_text_is_not_a_pattern():
    rows = [{"name": "open", "text": "Call (Bo)?", "checked": False}]
    assert tasks("\n- [ ] Call (Bo)?\n", tasks=rows, count=1) == (True, True, True)
    assert tasks("\n- [ ] Call \n", tasks=rows, count=1) == (True, False, True)


def test_export_from_the_additional_collection():
    text = ORIGINAL + "\nSee you on Monday\n"
    params = {**APPENDED, "export_path": OUT, "collected_apart": True}

    def result(files, **more):
        state = {**note(text), "validation_extra": {"collect_ok": True, "extra_files": files}}
        checks = RUNNER.run("x", state, [{"fn": "notes.export_of_appended_note", "params": {**params, **more}}], "")
        return [(c["ok"], bool(c.get("evidence_missing"))) for c in checks["checks"]]
    copy = {"exists": True, "text": text}
    assert result({OUT: copy}) == [(True, False), (True, False)]
    assert result({OUT: {**copy, "text": ORIGINAL}}) == [(True, False), (False, False)]
    assert result({OUT: {"exists": False}}) == [(False, False), (False, False)]
    assert result({}) == [(False, True), (False, True)]
    assert result({"/d/out copy.md": copy}) == [(True, False), (True, False)]
    assert result({"/d/out copy.md": copy}, literal_separator_prefixes=["out-"]) == [(False, True), (False, True)]
