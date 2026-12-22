"""Evidence of a macOS trial: delivery proofs, dispatched operations, snapshots and element labels."""
import pytest

from tests.conftest import ev
from tests.scoring.macos_rows_support import HOST_ORIGIN, episode, observed, op, sent
from tests.scoring.native_support import element, macos_card, macos_trial, ordered
from duplexcua.scoring.evidence import macos_rows as rows

CARD = macos_card("append")
BUTTON = element(7, "AXButton", title="Save", box=(10, 10, 40, 20))
WINDOW = element(1, "AXWindow", title="Notebook", box=(0, 0, 400, 300))
FIELD = element(8, "AXTextField", parent=1, value="Plans", description="title", box=(10, 50, 100, 20))


def test_delivery_end_dates_the_speech_end_without_trailing_silence():
    events = sent("e1", 10.0, 12.0, tail=0.5, uncertainty=0.04)
    assert rows.delivery_end(events, "e1") == {"id": "e1", "sent_samples": 16000, "expected_samples": None,
                                               "speech_end": 12.0, "stage": "sent", "uncertainty_s": 0.04}
    assert rows.delivery_end(events, "e1", 16000)["expected_samples"] == 16000


@pytest.mark.parametrize("events", [
    [], sent("e1", 10, 12) + sent("e1", 14, 16),                       # no end, two ends
    sent("e1", 10, 12, samples=0), sent("e1", 10, 12, stage="background_sent", completed=False, total_samples=16000),
    sent("e1", 10, 12, stage="background_sent", completed=True, total_samples=15000)])
def test_delivery_end_needs_one_complete_end_record(events):
    assert rows.delivery_end(events, "e1") is None


def test_delivery_end_rejects_another_sample_count_and_keeps_an_undated_end():
    events = sent("e1", 10.0, 12.0)
    assert rows.delivery_end(events, "e1", 15999) is None
    undated = [dict(e) for e in events]
    del undated[-1]["last_voiced_sample_engine_monotonic_s"]
    assert rows.delivery_end(undated, "e1")["speech_end"] is None
    implausible = [dict(e) for e in events]
    implausible[-1]["last_voiced_sample_engine_monotonic_s"] = 800.0     # more silence than the clip is long
    assert rows.delivery_end(implausible, "e1")["speech_end"] is None
    other_clock = [dict(e) for e in events]
    other_clock[-1]["clock_domain"] = "engine"
    assert rows.delivery_end(other_clock, "e1")["speech_end"] is None
    background = sent("e1", 10, 12, stage="background_sent", completed=True, total_samples=16000)
    assert rows.delivery_end(background, "e1")["stage"] == "background_sent"


def test_operations_join_request_dispatch_and_return_in_dispatch_order():
    events = ordered(op("b", "click", 6.0, 6.5, x=1, y=2), op("a", "type_text", 5.0, text="hi"),
                     op("hctx:1", "observe", 4.0, 4.1), op("c", "observe", 7.0, 7.2, error=True),
                     ev("tool_call", 8.0, stage="requested", call_id="d", name="click", arguments={}),
                     ev("tool_call", 9.0, stage="dispatched", call_id="e"),
                     ev("tool_call", 9.5, stage="dispatched", call_id="a"))
    assert rows.operations(events) == [
        {"id": "a", "name": "type_text", "arguments": {"text": "hi"}, "t": 5.0, "end_t": None, "error": None},
        {"id": "b", "name": "click", "arguments": {"x": 1, "y": 2}, "t": 6.0, "end_t": 6.5, "error": False},
        {"id": "c", "name": "observe", "arguments": {}, "t": 7.0, "end_t": 7.2, "error": True},
        {"id": "e", "name": None, "arguments": {}, "t": 9.0, "end_t": None, "error": None}]


def test_snapshots_are_dated_on_the_trial_clock_and_skip_unusable_documents(tmp_path):
    events = [observed(tmp_path, "0002", 8.0, [BUTTON], observation_id="obs-2", screen={"screen_id": "s2"}),
              observed(tmp_path, "0001", 4.0, [WINDOW], focused_element={"description": "title"}),
              observed(tmp_path, "0003", 9.0, []),                                   # no elements
              observed(tmp_path, "0004", 9.5, [BUTTON], ok=False),
              dict(observed(tmp_path, "0005", 9.6, [BUTTON]), observation="observations/0099.json"),
              dict(observed(tmp_path, "0006", 9.7, [BUTTON]), name="click"), episode(20.0)]
    trial = macos_trial(CARD, events, directory=tmp_path)
    first, second = rows.snapshots(trial)
    assert (first["t"], first["id"], first["observation"]) == (pytest.approx(4.0), "obs-1", "observations/0001.json")
    assert first["focused_element"] == {"description": "title"} and len(first["digest"]) == 64
    assert (second["screen_id"], second["elements"]) == ("s2", [BUTTON])
    assert rows.has_component_log(trial) and not rows.has_component_log(macos_trial(CARD, [episode(1.0)]))


def test_snapshots_need_the_clock_origin_of_the_episode_end(tmp_path):
    events = [observed(tmp_path, "0001", 4.0, [WINDOW]), ev("episode_end", 20.0, reason="terminate")]
    with pytest.raises(ValueError, match="clock origin"):
        rows.snapshots(macos_trial(CARD, events, directory=tmp_path))
    assert HOST_ORIGIN > 0


def frame(t, elements, observation_id="obs-1", **fields):
    return {"t": t, "id": observation_id, "screen_id": fields.pop("screen_id", "s1"),
            "observation": f"observations/{int(t):04d}.json", "digest": "d", "elements": elements, **fields}


def operation(name, t, call_id="c1", error=False, end=None, **arguments):
    return {"id": call_id, "name": name, "arguments": arguments, "t": t, "end_t": end, "error": error}


def test_element_label_by_id_or_by_the_smallest_box_at_a_point():
    shot = frame(1.0, [WINDOW, BUTTON, FIELD])
    assert rows.element_label(shot, {"element_id": 7}) == "AXButton Save"
    assert rows.element_label(shot, {"x": 20, "y": 20}) == "AXButton Save"
    assert rows.element_label(shot, {"x": 300, "y": 200}) == "AXWindow Notebook"
    assert rows.element_label(shot, {"element_id": 99}) == "" and rows.element_label(shot, {}) == ""
    assert rows.snapshot_text(shot) == "notebook\n\n\nsave\n\n\n\nplans\ntitle"


def test_target_element_is_resolved_only_from_an_earlier_snapshot():
    frames = [frame(1.0, [WINDOW, BUTTON]), frame(5.0, [WINDOW, FIELD], "obs-2")]
    by_id = operation("click", 2.0, element_id=7, observation_id="obs-1")
    assert rows.target_element(by_id, frames, [by_id]) == BUTTON
    too_early = operation("click", 0.5, element_id=7, observation_id="obs-1")
    assert rows.target_element(too_early, frames, [too_early]) is None
    by_point = operation("click", 6.0, x=20, y=55, screen_id="s1")
    assert rows.target_element(by_point, frames, [by_point]) == FIELD
    other_screen = operation("click", 6.0, x=20, y=55, screen_id="s9")
    assert rows.target_element(other_screen, frames, [other_screen]) is None
    stale = [operation("click", 5.5, "c0", x=1, y=1), by_point]          # something happened since the snapshot
    assert rows.target_element(by_point, frames, stale) is None
    assert rows.target_element(operation("press_key", 6.0, key="a"), frames, []) is None


def test_target_element_rejects_overlapping_siblings():
    twin = element(9, "AXButton", title="Other", box=(10, 10, 40, 20))
    frames = [frame(1.0, [BUTTON, twin])]
    click = operation("click", 2.0, x=20, y=20, screen_id="s1")
    assert rows.target_element(click, frames, [click]) is None


def test_labels_from_the_latest_snapshot_or_from_the_named_observation():
    frames = [frame(1.0, [WINDOW, BUTTON]), frame(5.0, [FIELD], "obs-2")]
    ops = [operation("click", 6.0, "a", element_id=7, observation_id="obs-1"),
           operation("click", 6.5, "b", x=20, y=55),
           operation("drag_drop", 7.0, "c", source_id=7, target_id=1, observation_id="obs-1"),
           operation("click", 0.5, "d", element_id=7, observation_id="obs-1")]
    latest = rows.label_by_latest(ops, frames)
    assert [o["label"] for o in latest] == ["AXButton Save", "AXTextField  title Plans", "", ""]
    assert latest[0]["observation"] == "observations/0001.json" and latest[3]["observation"] is None
    source = rows.label_by_source(ops, frames)
    assert [o["label"] for o in source] == ["AXButton Save", "AXTextField  title Plans",
                                            "AXButton Save \u2192 AXWindow Notebook", ""]
    assert [o["observation"] for o in source] == ["observations/0001.json", "observations/0005.json",
                                                  "observations/0001.json", None]


def test_typed_text_is_the_lower_cased_text_or_set_value():
    assert rows.typed_text(operation("type_text", 1.0, text="Plans")) == "plans"
    assert rows.typed_text(operation("element_action", 1.0, action="set_value", value="New Title")) == "new title"
    assert rows.typed_text(operation("element_action", 1.0, action="press", value="x")) == ""
    assert rows.typed_text(operation("click", 1.0, x=1, y=1)) == ""
