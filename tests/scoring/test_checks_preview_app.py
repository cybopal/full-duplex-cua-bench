"""The viewer and the clipboard."""
import pytest

from duplexcua.scoring.checks import preview_app  # noqa: F401 - registers the checks

from tests.scoring.pdf_support import run


def running(application, **params):
    return run("preview.running", {"preview": application}, params)["preview_running"]


def test_running():
    assert running({"running": True}) and running({"running": 1, "windows": 5})
    assert not running({"running": False}) and not running({}) and not running(None)


def test_running_with_a_window_title():
    assert running({"running": True, "windows": ["Annual Report.pdf", "Open"]}, window_title="Annual Report")
    assert running({"running": True, "windows": [{"title": "Annual Report.pdf"}]}, window_title="Annual Report")
    assert not running({"running": True, "windows": ["Open"]}, window_title="Annual Report")
    assert not running({"running": True, "windows": None}, window_title="Annual Report")
    assert not running({"running": False, "windows": ["Annual Report.pdf"]}, window_title="Annual Report")


def test_unreadable_application_record():
    with pytest.raises(AttributeError):
        running(["x"])
    with pytest.raises(TypeError):
        running({"running": True, "windows": 5}, window_title="Annual Report")


def clipboard(text, expected="The meeting is on Friday."):
    checks = run("preview.clipboard_text", {"clipboard": text}, {"expected_sentence": expected})
    return checks["clipboard_exact_sentence"]


def test_clipboard_text():
    assert clipboard("The meeting is on Friday.") and clipboard("  The meeting\nis on  Friday.\n")
    assert not clipboard("The meeting is on Friday") and not clipboard("the meeting is on friday.")
    assert not clipboard("Hello. The meeting is on Friday.") and not clipboard("") and not clipboard(None)
    assert run("preview.clipboard_text", {}, {"expected_sentence": ""}) == {"clipboard_exact_sentence": True}
    with pytest.raises(AttributeError):
        clipboard(["The meeting is on Friday."])
    with pytest.raises(KeyError):
        run("preview.clipboard_text", {}, {})
