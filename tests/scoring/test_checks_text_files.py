"""Plain text files rewritten in place."""
import base64

from duplexcua.scoring.checks import text_files  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner
from duplexcua.scoring.checks.text_files import in_scope

RUNNER = RegistryRunner()
WS = "/ws"
SCOPE = {"prefix": "notes/", "suffix": ".txt", "excluded": ["old"]}


def f(raw: bytes):
    return {"type": "file", "data": base64.b64encode(raw).decode()}


def run(fn, final, initial, **params):
    entry = {"fn": fn, "params": {"section": "app", "workspace": WS, **params}, "on_error": "required_evidence"}
    collected = {"app": {"files": final}, "initial": {"app": {"files": initial}}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", collected, [entry], "")["checks"]}


def unix(final: bytes, initial: bytes = b"\xef\xbb\xbfa,b\r\nc,d\r\n"):
    return run("text_files.unix_text", {"/ws/t.csv": f(final)}, {"/ws/t.csv": f(initial)}, converted=["t.csv"])


def test_unix_text():
    assert unix(b"a,b\nc,d\n") == {"utf8_lf_exact:t.csv": True}
    assert unix(b"a,b\nc,d\n", b"a,b\r\nc,d\r\n") == {"utf8_lf_exact:t.csv": True}


def test_mark_carriage_return_or_other_text_fail():
    assert unix(b"\xef\xbb\xbfa,b\nc,d\n") == {"utf8_lf_exact:t.csv": False}
    assert unix(b"a,b\r\nc,d\n") == {"utf8_lf_exact:t.csv": False}
    assert unix(b"a,b\nc,d") == {"utf8_lf_exact:t.csv": False}


def test_unix_text_checks_follow_the_parameter_order_and_stop_at_an_unreadable_file():
    files = {"/ws/a": f(b"x\n"), "/ws/b": f(b"y\n")}
    reordered = run("text_files.unix_text", files, files, converted=["b", "a"])
    assert list(reordered) == ["utf8_lf_exact:b", "utf8_lf_exact:a"]
    assert run("text_files.unix_text", {"/ws/a": f(b"x\n")}, files, converted=["a", "b"]) == {
        "utf8_lf_exact:a": True, "required_evidence": False}
    assert run("text_files.unix_text", {"/ws/a": f(b"\xff")}, {"/ws/a": f(b"x")}, converted=["a"]) == {
        "required_evidence": False}


def test_in_scope():
    assert in_scope("notes/a.txt", SCOPE) and in_scope("notes/deep/a.txt", SCOPE)
    assert not in_scope("a.txt", SCOPE) and not in_scope("notes/a.md", SCOPE)
    assert not in_scope("notes/old/a.txt", SCOPE) and in_scope("notes/older/a.txt", SCOPE)


def replaced(final, initial):
    return run("text_files.replaced", final, initial, scope=SCOPE, find="cat", replacement="dog")


def test_replaced_in_scope_and_untouched_elsewhere():
    initial = {"/ws": {"type": "dir"}, "/ws/notes/a.txt": f(b"cat cat\n"), "/ws/notes/old/b.txt": f(b"cat\n"),
               "/ws/c.txt": f(b"cat\n")}
    done = {"/ws/notes/a.txt": f(b"dog dog\n"), "/ws/notes/old/b.txt": f(b"cat\n"), "/ws/c.txt": f(b"cat\n")}
    assert replaced(done, initial) == {"text_exact:notes/a.txt": True, "text_exact:notes/old/b.txt": True,
                                       "text_exact:c.txt": True}
    everywhere = {path: f(b"dog\n") for path in done}
    assert replaced(everywhere, initial) == {"text_exact:notes/a.txt": False, "text_exact:notes/old/b.txt": False,
                                             "text_exact:c.txt": False}
    assert replaced({**done, "/ws/notes/a.txt": f(b"dog cat\n")}, initial)["text_exact:notes/a.txt"] is False


def test_a_missing_file_ends_the_checks():
    initial = {"/ws/c.txt": f(b"cat\n"), "/ws/d.txt": f(b"x")}
    assert replaced({"/ws/c.txt": f(b"cat\n")}, initial) == {"text_exact:c.txt": True, "required_evidence": False}
