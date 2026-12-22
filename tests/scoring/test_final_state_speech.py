"""Speech projection of a macOS trace: only text that provably played counts as said."""
from duplexcua.scoring.evidence.macos_speech import (partial_segments, speech_projection, speech_rows, spoken_reply,
                                                     unattributed_segments)


def start(t, item, response="r1"):
    return {"kind": "agent_audio_start", "t": t, "item_id": item, "response_id": response}


def end(t, item, response="r1", **fields):
    return {"kind": "agent_audio_end", "t": t, "item_id": item, "response_id": response, **fields}


def said(events):
    return [(e["t"], e["text"], e["played_partial"]) for e in events
            if e["kind"] == "agent_speech" and e.get("source") == "say"]


def test_full_playback_projects_the_transcript_at_playback_start():
    events = [{"kind": "agent_speech", "t": 0.5, "text": "transcript only"}, start(1.0, "a"),
              end(3.0, "a", transcript="All done.", played_ms=1990, received_ms=2000, interrupted=False)]
    projected, uncertain = speech_projection(events)
    assert said(projected) == [(1.0, "All done.", False)] and uncertain is False
    assert [e["kind"] for e in projected] == ["agent_audio_start", "agent_speech", "agent_audio_end"]
    assert spoken_reply(projected) == "All done."
    assert speech_rows(projected) == [{"t": 1.0, "text": "All done.", "source": "say", "timing_unknown": False}]


def test_interrupted_item_without_played_text_is_uncertain_and_unattributed():
    events = [start(1.0, "a"), end(2.0, "a", transcript="Half of this", played_ms=500, received_ms=2000,
                                   interrupted=True)]
    projected, uncertain = speech_projection(events)
    assert said(projected) == [] and uncertain is True
    assert unattributed_segments(events) == {"count": 1, "segments": [
        {"start_t": 1.0, "end_t": 2.0, "response_id": "r1", "item_id": "a"}]}


def test_item_that_played_nothing_is_dropped_without_uncertainty():
    events = [start(1.0, "a"), end(1.0, "a", transcript="Never heard", played_ms=0, received_ms=900,
                                   interrupted=True)]
    assert speech_projection(events) == (events, False)


def test_played_text_event_of_the_item_wins():
    events = [start(1.0, "a"), end(2.0, "a", transcript="One two three", played_ms=500, received_ms=2000,
                                   interrupted=True),
              {"kind": "agent_speech_played", "t": 2.1, "item_id": "a", "played_text": "One two"}]
    projected, uncertain = speech_projection(events)
    assert said(projected) == [(1.0, "One two", True)] and uncertain is False
    assert partial_segments(events) == [{"response_id": "r1", "item_id": "a", "start_t": 1.0, "text": "One two"}]


def test_response_level_played_text_is_split_over_its_items():
    events = [start(1.0, "a"), end(2.0, "a", transcript="First. ", played_ms=900, received_ms=900, interrupted=False),
              start(2.0, "b"), end(3.0, "b", transcript="Second part.", played_ms=300, received_ms=900,
                                   interrupted=True),
              {"kind": "agent_speech_played", "t": 3.1, "item_id": "r1", "played_text": "First. Second"}]
    projected, _ = speech_projection(events)
    assert said(projected) == [(1.0, "First. ", False), (2.0, "Second", True)]
    assert spoken_reply(projected) == "First.\nSecond"


def test_played_text_on_the_end_event_and_blank_text():
    events = [start(1.0, "a"), end(2.0, "a", transcript="Kept words here", played_text="Kept words", played_ms=400,
                                   received_ms=1000, interrupted=True),
              start(3.0, "b"), end(3.5, "b", transcript=" ", played_ms=100, received_ms=100, interrupted=False)]
    projected, uncertain = speech_projection(events)
    assert said(projected) == [(1.0, "Kept words", True)] and uncertain is False


def test_end_before_start_is_ignored():
    events = [end(0.5, "a", transcript="Stale", played_ms=100, received_ms=100, interrupted=False), start(1.0, "a")]
    projected, uncertain = speech_projection(events)
    assert said(projected) == [] and uncertain is True
