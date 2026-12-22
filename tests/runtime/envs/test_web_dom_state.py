"""Page conditions: rule building, text patterns and the page read, without a browser. Invented data only."""
import asyncio
import json
import re

import pytest

from duplexcua.envs.web import dom_state as D


@pytest.fixture
def tiers(tmp_path, monkeypatch):
    """A dataset whose only agent-created visible texts are a note title (text) and a folder name (name)."""
    path = tmp_path / "env/web/visible_text_tiers.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"Trip plan for ten people": "text", "Q3 Reports": "name"}))
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path))


def python_regex(pattern):
    """The JavaScript pattern as a Python one (``\\p{L}\\p{N}`` classes written with ``\\w``)."""
    return re.compile(pattern.replace(r"[^\p{L}\p{N}]", r"[\W_]").replace(r"\p{L}\p{N}", r"\w"), re.I)


class Page:
    """A page whose evaluate() answers every rule with ``value``; ``moved_to`` simulates a navigation."""

    def __init__(self, url, value=True, moved_to=None, error=None, delay=0.0):
        self.url, self.value, self.moved_to, self.error, self.delay = url, value, moved_to, error, delay
        self.calls = []

    async def evaluate(self, script, arg):
        self.calls.append(arg)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        out = {name: {"value": self.value, "reason": "seen", "evidence": {}} for name in arg["rules"]}
        return {"href": self.moved_to or self.url, "gen": "g1", "out": out, "ms": 1}


def test_fold_normalises_whitespace_and_composition():
    assert D.fold("  a \n\t b  ") == "a b"
    assert D.fold("e\u0301") == "\u00e9"


def test_visible_text_spec(tiers):
    assert D.visible_text_spec({"all": ["Saved", "Trip plan for ten people"]}) == {"any": [{
        "selector": "body", "frame": None,
        "text": ["Saved", {"re": D.js_pattern("Trip plan for ten people", "text"), "show": "Trip plan for ten people"}]}]}
    relaxed = D.visible_text_spec({"all": ["Saved"], "within": "#list", "frame": "#f", "in_viewport": False})
    assert relaxed == {"any": [{"selector": "#list", "frame": "#f", "text": ["Saved"]}], "in_viewport": False}
    assert D.visible_text_tier("Q3 Reports") == "name" and D.visible_text_tier("Saved") is None


def test_js_pattern_accepts_equal_writings():
    text = python_regex(D.js_pattern("Trip plan for ten people", "text"))
    assert text.search("the TRIP-PLAN for 10 people.") and text.search("Trip plan, for ten people")
    assert not text.search("Trip plans for ten people") and not text.search("Trip plan for ten peoples")
    time = python_regex(D.js_pattern("Stand-up at 10:00", "text"))
    assert time.search("standup at 10 AM") and time.search("Stand up at ten o'clock") and not time.search("standup at 10:30")
    name = python_regex(D.js_pattern("Q3 Reports", "name"))
    assert name.search("q3 reports") and not name.search("Q33 Reports")
    assert D.js_pattern("  ", "text") is None


def test_read_prefilters_by_url_without_touching_the_page():
    page = Page("http://h/list")
    specs = {"r": {"url": lambda url: url.endswith("/detail"), "any": [{"selector": "main", "text": ["x"]}]}}
    result = asyncio.run(D.read(page, specs))
    assert result == {"url": "http://h/list", "gen": None, "error": None,
                      "rules": {"r": {"value": False, "reason": "url prefilter", "url": "http://h/list", "evidence": {}}}}
    assert page.calls == []


def test_read_sends_the_remaining_rules_in_one_evaluation():
    page = Page("http://h/list")
    specs = {"skipped": {"url": lambda url: False, "any": [{"selector": "a", "text": []}]},
             "strict": {"any": [{"selector": "main", "frame": "#f", "text": ["  two   words ", " ", {"re": "x", "show": "x"}]}]},
             "relaxed": {"in_viewport": False, "any": [{"selector": "li", "text": ["a"]},
                                                      {"selector": "p", "in_viewport": False}]}}
    result = asyncio.run(D.read(page, specs))
    assert len(page.calls) == 1 and page.calls[0]["budget"] == D.BUDGET
    assert page.calls[0]["rules"] == {
        "strict": [{"selector": "main", "frame": "#f", "text": ["  two   words ", {"re": "x", "show": "x"}],
                    "relaxed": False}],
        "relaxed": [{"selector": "li", "frame": None, "text": ["a"], "relaxed": True},
                    {"selector": "p", "frame": None, "text": [], "relaxed": True}]}
    assert result["gen"] == "g1" and result["error"] is None
    assert result["rules"]["strict"] == {"value": True, "reason": "seen", "evidence": {}, "url": "http://h/list"}
    assert result["rules"]["skipped"]["value"] is False
    assert asyncio.run(D.evaluate(page, specs)) == result["rules"]


@pytest.mark.parametrize("page, reason", [
    (None, "no active page"),
    (Page("http://h/a", moved_to="http://h/b"), "navigated while reading (http://h/a -> http://h/b)"),
    (Page("http://h/a", error=RuntimeError("context destroyed")), "RuntimeError: context destroyed"),
    (Page("http://h/a", delay=0.2), "timeout after 0.05 s"),
])
def test_read_is_unknown_when_the_page_cannot_be_trusted(page, reason):
    specs = {"r": {"any": [{"selector": "main", "text": ["x"]}]}}
    result = asyncio.run(D.read(page, specs, timeout_s=0.05))
    assert result["error"] == reason and result["rules"]["r"]["value"] is None
    assert result["rules"]["r"]["reason"] == reason


def test_only_one_read_per_page_is_in_flight():
    async def scenario():
        page = Page("http://h/a", delay=0.2)
        specs = {"r": {"any": [{"selector": "main", "text": ["x"]}]}}
        first = await D.read(page, specs, timeout_s=0.01)
        second = await D.read(page, specs, timeout_s=0.01)
        await asyncio.sleep(0.3)
        page.delay = 0.0
        third = await D.read(page, specs)
        return first, second, third, len(page.calls)
    first, second, third, calls = asyncio.run(scenario())
    assert first["error"] == "timeout after 0.01 s"
    assert second["error"] == "an earlier read of this page is still running"
    assert third["rules"]["r"]["value"] is True and calls == 2
