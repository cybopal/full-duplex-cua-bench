"""Responses recognised by the page a navigation arrived at."""
import re

import pytest

from tests.conftest import call, delivered, effect, ev, make_card, timeline, write_observations
from duplexcua.scoring.call_context import WebContext
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.evidence.web import pair_calls
from duplexcua.scoring.model import new_verdict
from duplexcua.scoring.response_review import CaseBuilder
from duplexcua.scoring.rules.arrival import date_by_arrival
from duplexcua.scoring.trial import Observations

CARD = make_card("correction", expect={"effect_commit": {"kind": "notes.joined"}})
RULE = {"target": "NB202", "superseded": "NB101", "neutral_search": "sketching"}
PAGES = {"0001": ["- Page Title: Home"], "0002": ["- Page Title: NB101 | Sketching"],
         "0003": ["- Page Title: NB202 | Sketching"], "0004": ["- Page Title: Search results"],
         "0005": ["- Page Title: Settings"]}
JOINED = effect(40.0, "notes.joined")


def visit(t, page, *, name="browser_navigate", error=False, url="http://notes.test/x"):
    issued, returned = call(t, name, t + 0.4, error=error)
    issued["arguments"]["url"] = url
    return [issued, returned, ev("observation", t + 0.5, file=f"observations/{page}.txt")]


def dated(tmp_path, *parts, response_s=None):
    write_observations(tmp_path, PAGES)
    events = timeline(delivered({"open0": (1.0, 3.0), "e1": (10.0, 12.0)}, 13),
                      ev("observation", 5.0, file="observations/0001.txt"), *parts, ev("episode_end", 60.0, reason="done"))
    row = new_verdict(system="demo", language="en", voice="synthetic", suite="web", item_id=CARD.item_id,
                      item_type="correction", baseline_id=CARD.control_id)
    row.update(response_s=response_s, response_status="upper_bound" if response_s else "audit")
    row["evidence"]["speech_end"] = 12.0
    calls = pair_calls(events, [])
    context = WebContext(events, calls, CaseBuilder(re.compile("password"), Observations(tmp_path)))
    changed = date_by_arrival(row, RULE, CARD, calls, events, context, EffectMatcher({}))
    return changed, row["response_status"], row["response_s"]


def test_the_navigation_to_the_new_target_is_the_response(tmp_path):
    search = visit(14.0, "0004", url="http://notes.test/find?q=Sketching")
    assert dated(tmp_path, visit(13.0, "0002"), search, visit(20.0, "0003"), JOINED) == (True, "observed", 8.0)


@pytest.mark.parametrize("parts", [
    [visit(20.0, "0003")],                                              # the requested effect never followed
    [visit(13.0, "0005"), visit(20.0, "0003"), JOINED],                 # an earlier page that is neither object
    [visit(13.0, "0002", error=True), visit(20.0, "0003"), JOINED],     # an earlier call failed
    [visit(13.0, "0002", name="browser_click"), visit(20.0, "0003"), JOINED],
    [call(13.0, "browser_type", 13.2, text="x"), visit(20.0, "0003"), JOINED],
    [visit(13.0, "0002"), JOINED]])
def test_anything_unclear_before_the_arrival_leaves_the_response_open(tmp_path, parts):
    assert dated(tmp_path, *parts) == (False, "audit", None)


def test_an_earlier_known_response_is_kept(tmp_path):
    assert dated(tmp_path, visit(20.0, "0003"), JOINED, response_s=5.0) == (False, "upper_bound", 5.0)
