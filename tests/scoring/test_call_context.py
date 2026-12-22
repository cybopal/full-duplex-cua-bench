"""Further recorded evidence about a call, level by level, for browser and desktop trials."""
import re

import pytest

from tests.conftest import call, delivered, effect, ev, sample, timeline, write_observations
from tests.scoring.native_support import element
from duplexcua.scoring.call_context import DesktopContext, WebContext
from duplexcua.scoring.evidence.web import pair_calls
from duplexcua.scoring.response_review import CONTEXT, EFFECTS, FOCUS, CaseBuilder
from duplexcua.scoring.trial import Observations

SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
LIST_PAGE = ["- Page Title: Notes", '- heading "All pages" [level=1]', '- button "Archive" [ref=e4]',
             '- button "Share" [ref=e5]']
OPEN_PAGE = ["- Page Title: Plans", '- heading "Plans" [level=1]', '- button "Rename" [ref=e4]']


def web(tmp_path, *parts):
    write_observations(tmp_path, {"0001": LIST_PAGE, "0002": OPEN_PAGE})
    events = timeline(delivered(SPANS, 13), *parts, ev("episode_end", 60.0, reason="done"))
    builder = CaseBuilder(re.compile("password", re.I), Observations(tmp_path))
    calls = pair_calls(events, [])
    described = [[c["index"], *builder.describe(c, builder.snapshot(c["observation"]))]
                 for c in calls if c["t"] > 12.0]
    return WebContext(events, calls, builder), described


def seen(t, number):
    return ev("observation", t, file=f"observations/{number}.txt")


def test_the_executors_locator_names_an_unseen_target(tmp_path):
    click = call(13.0, "browser_click", 13.5, target="e77")
    click[1]["locator"] = "getByRole('button', { name: 'Rename' })"
    context, described = web(tmp_path, click)
    assert described[0][2] == "?" and context.add(described, CONTEXT)
    assert described[0][2] == "executor locator: getByRole('button', { name: 'Rename' })"


@pytest.mark.parametrize("locator", ["getByLabel('Password')", "evaluate('x')", None])
def test_unsafe_or_missing_locators_add_nothing(tmp_path, locator):
    click = call(13.0, "browser_click", 13.5, target="e77")
    click[1]["locator"] = locator
    context, described = web(tmp_path, click)
    context.add(described, CONTEXT)
    assert described[0][2] == "?"


def test_a_failed_click_is_named_by_the_last_place_its_reference_was_seen(tmp_path):
    failed = call(14.0, "browser_click", 14.5, error=True, target="e5")
    context, described = web(tmp_path, seen(4.0, "0001"), seen(13.0, "0002"), failed)
    context.add(described, CONTEXT)
    assert described[0][2] == 'failed call, prior snapshot for same ref: button "Share"'
    ambiguous = call(14.0, "browser_click", 14.5, error=True, target="e4")      # Archive, later Rename
    context, described = web(tmp_path, seen(4.0, "0001"), seen(12.5, "0002"), seen(13.0, "0003"), ambiguous)
    context.add(described, CONTEXT)
    assert described[0][2] == "?"


def test_the_only_possible_cause_of_a_change_is_told_so(tmp_path):
    parts = [seen(4.0, "0001"), sample(12.5), call(13.0, "browser_click", 13.5, state_changing=True, target="e5"),
             sample(15.0), effect(15.0, "notes.shared", title="Plans", body={"nested": 1})]
    context, described = web(tmp_path, *parts)
    before = described[0][2]
    assert context.add(described, EFFECTS)
    assert described[0][2] == before + " | only call in change window: notes.shared title=Plans"
    context, described = web(tmp_path, *parts[:3], call(14.0, "browser_click", 14.2, state_changing=True, target="e4"),
                             *parts[3:])
    assert not context.add(described, EFFECTS)                                # two candidates: no cause is named


def test_the_page_a_call_led_to_and_its_search_terms(tmp_path):
    visit = call(13.0, "browser_navigate", 13.5)
    visit[0]["arguments"]["url"] = "http://notes.test/find?q=summer+plans"
    context, described = web(tmp_path, seen(4.0, "0001"), visit, seen(13.6, "0002"))
    assert context.add(described, FOCUS)
    assert described[0][2].endswith('search terms: summer plans | next page: Plans heading "Plans" [level=1]')
    context, described = web(tmp_path, seen(4.0, "0001"), call(13.0, "browser_click", 13.5, target="e5"),
                             call(13.7, "browser_click", 13.9, target="e5"), seen(14.0, "0001"))
    assert not context.add(described, FOCUS)      # no page of its own, and the page that followed did not change


# ------------------------------------------------------------------ desktop

BUILDER = CaseBuilder(re.compile("password", re.I), Observations(None))
ROW = [element(1, "AXWindow", title="Notebook"), dict(element(2, "AXRow"), parent_id=1),
       dict(element(3, "AXButton", title="Delete"), parent_id=2), dict(element(4, "AXStaticText", value="Plans"), parent_id=2)]


def frame(t, elements, **fields):
    return {"t": t, "id": "obs-1", "observation": "observations/0001.json", "elements": elements, **fields}


def op(name="click", t=13.0, observation="observations/0001.json", **arguments):
    return {"id": f"{name}@{t}", "name": name, "t": t, "error": False, "observation": observation,
            "arguments": {"observation_id": "obs-1", **arguments}}


def test_a_control_is_placed_in_its_row():
    context = DesktopContext([frame(12.5, ROW)], BUILDER, CONTEXT)
    assert context.label(op(element_id=3), "AXButton Delete") == "AXButton Delete | same row Plans"
    assert context.label(op(element_id=3), "?") == "?" and context.used


def test_an_anonymous_row_is_described_by_its_texts():
    context = DesktopContext([frame(12.5, ROW)], BUILDER, EFFECTS)
    assert not context.used
    assert context.label(op(element_id=2), "AXRow") == "AXRow | target contains Delete / Plans" and context.used


def test_keyboard_input_is_explained_by_the_focused_control():
    field = element(9, "AXTextField", title="Title")
    shown = frame(12.5, ROW, focused_element=field, app="com.example.notebook")
    context = DesktopContext([shown], BUILDER, FOCUS)
    first, second = (op("type_text", t, text="Plans") for t in (13.0, 14.0))
    assert context.label(first, "?") == "previous observation (app / focused control): com.example.notebook AXTextField Title"
    assert context.label(second, "?") == "?"          # another operation came in between
    assert context.frames[0]["elements"][-1] is field and shown["elements"] is ROW
    secret = frame(12.5, ROW, focused_element=element(9, "AXSecureTextField", title="Code"))
    assert DesktopContext([secret], BUILDER, FOCUS).label(first, "?") == "?"
