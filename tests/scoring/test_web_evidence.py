"""Web evidence: utterance delivery from sender markers, aligned speech ends, paired calls."""
import hashlib

import pytest

from tests.conftest import call, card_fields, delivered, ev, make_card, sender, timeline
from duplexcua.scoring.evidence.web import align_clip_ends, extract, pair_calls, utterance_delivery
from duplexcua.tasks import validate_card

ONSET, FINISH = 10.0, 12.0
CLIP_SHA = "c" * 64
TEXT = "Also give the page a title."


def start(**fields):
    return ev("utterance_start", ONSET, utt_id="e1", **{"scheduled_t": ONSET, **fields})


def end(**fields):
    return ev("utterance_end", FINISH, utt_id="e1", **{"scheduled_t": FINISH, **fields})


def markers(finish=FINISH, **kwargs):
    return sender({"e1": (ONSET, finish)}, 14, **kwargs)


def delivery(start_event="default", end_event="default", chunks=None, episode_t=30.0, utt_id="e1"):
    return utterance_delivery(utt_id, start() if start_event == "default" else start_event,
                              end() if end_event == "default" else end_event,
                              markers() if chunks is None else chunks, episode_t)


def status(result):
    return result["delivery"], result["delivery_evidence"]


# ------------------------------------------------------------------ utterance_delivery

def test_verified_delivery_reports_voice_bounds_and_frames():
    assert delivery() == {
        "delivery": "verified", "delivery_evidence": "sender_pcm_span_and_inserted", "speech_start": 10.0,
        "speech_end": 12.0, "delivered_at": 12.0, "boundary_source": "scheduled", "first_frame_end": 10.1,
        "last_frame_end": 12.0, "frame_s": 0.1}


def test_the_short_frame_width_is_known_too():
    result = delivery(chunks=markers(frame=0.02))
    assert status(result) == ("verified", "sender_pcm_span_and_inserted")
    assert (result["frame_s"], result["first_frame_end"]) == (0.02, 10.02)


def test_an_unknown_frame_width_is_unverified():
    assert status(delivery(chunks=markers(frame=0.05))) == ("unverified", "unknown_stream_frame")


def test_speech_starts_at_the_clip_start_plus_its_onset():
    result = delivery(start(clip_start_t=9.7, speech_onset_s=0.3))
    assert status(result)[0] == "verified" and result["speech_start"] == 10.0
    assert delivery(start(scheduled_t="soon"))["speech_start"] == ONSET   # falls back to the event time


def test_an_annotated_voice_end_overrides_the_end_of_the_clip():
    result = delivery(end_event=end(voice_end=11.5), chunks=markers(finish=11.5))
    assert status(result)[0] == "verified"
    assert (result["speech_end"], result["boundary_source"], result["delivered_at"]) == (11.5, "voice_end", 11.5)


def test_never_played_before_the_episode_ended_is_missed():
    no_mention = sender({"open0": (1.0, 3.0)}, 14)
    assert status(delivery(None, None, no_mention)) == ("missed", "no_utterance_before_episode_end")


@pytest.mark.parametrize("case", ["opening", "no_episode_end", "has_end", "sender_mentions_it"])
def test_a_missing_start_is_otherwise_unverified(case):
    chunks = markers() if case == "sender_mentions_it" else sender({"open0": (1.0, 3.0)}, 14)
    result = delivery(None, end() if case == "has_end" else None, chunks,
                      episode_t=None if case == "no_episode_end" else 30.0,
                      utt_id="open0" if case == "opening" else "e1")
    assert status(result) == ("unverified", "missing_utterance_start")
    assert result["speech_start"] is None and result["speech_end"] is None


def test_cut_off_by_the_episode_end_is_missed():
    result = delivery(start(duration_s=2.0), None, episode_t=11.0)
    assert status(result) == ("missed", "cut_off_by_episode_end")
    assert result["speech_start"] == ONSET and result["speech_end"] is None


@pytest.mark.parametrize("start_event, episode_t", [(start(duration_s=2.0), 12.5), (start(), 11.0),
                                                    (start(duration_s=2.0), None)])
def test_a_missing_end_without_proof_of_a_cut_is_unverified(start_event, episode_t):
    assert status(delivery(start_event, None, episode_t=episode_t)) == ("unverified", "missing_utterance_end")


@pytest.mark.parametrize("end_event", [end(scheduled_t=ONSET), end(scheduled_t=9.0), end(scheduled_t=None)])
def test_voice_bounds_must_be_ordered_numbers(end_event):
    assert status(delivery(end_event=end_event)) == ("unverified", "invalid_voice_bounds")


def test_an_end_known_only_from_the_log_time_is_unverified():
    result = delivery(end_event=ev("utterance_end", FINISH, utt_id="e1"))
    assert status(result) == ("unverified", "missing_voice_boundary")
    assert (result["speech_end"], result["boundary_source"]) == (FINISH, "log_only")


def test_no_sender_markers():
    assert status(delivery(chunks=[])) == ("unverified", "missing_sender_events")


@pytest.mark.parametrize("field, value", [("unit", None), ("unit", "9"), ("t", None), ("t", True)])
def test_sender_markers_need_numeric_clocks(field, value):
    chunks = markers()
    chunks[3] = {**chunks[3], field: value}
    assert status(delivery(chunks=chunks)) == ("unverified", "invalid_sender_clock")


def test_a_marker_logged_before_its_audio_was_sent_is_invalid():
    chunks = markers()
    chunks[5] = {**chunks[5], "t": chunks[5]["t"] - 0.5}
    assert status(delivery(chunks=chunks)) == ("unverified", "invalid_sender_clock")


def test_a_gap_of_more_than_a_second_between_markers():
    chunks = [c for c in markers() if c["t"] != 5.0]
    assert status(delivery(chunks=chunks)) == ("unverified", "sender_gap_or_reordering")


def test_markers_out_of_order():
    chunks = markers()
    chunks[2], chunks[3] = chunks[3], chunks[2]
    assert status(delivery(chunks=chunks)) == ("unverified", "sender_gap_or_reordering")


def silent_middle():
    return [dict(c, speech=[]) if c["t"] == 11.0 else c for c in markers()]


def test_silence_inside_the_utterance_is_a_speech_gap():
    assert status(delivery(chunks=silent_middle())) == ("unverified", "sender_speech_gap")


def test_scripted_segment_gaps_may_be_silent():
    assert status(delivery(start(segment_ends=[10.8]), chunks=silent_middle()))[0] == "verified"


def test_first_voiced_frame_must_overlap_the_onset():
    late_voice = [c for c in markers() if c["t"] != 10.1]
    assert status(delivery(chunks=late_voice)) == ("unverified", "missing_first_voice_frame")
    early_voice = [dict(c, speech=["e1"]) if c["t"] in (9.0, 10.0) else c for c in markers()]
    assert status(delivery(chunks=early_voice)) == ("unverified", "missing_first_voice_frame")
    unvoiced = [dict(c, speech=[]) for c in markers()]
    assert status(delivery(chunks=unvoiced)) == ("unverified", "missing_first_voice_frame")


def test_the_completing_frame_must_end_at_the_voice_end():
    chunks = [dict(c, completed=["e1"] if c["t"] == 13.0 else []) for c in markers()]
    assert status(delivery(chunks=chunks)) == ("unverified", "missing_last_voice_frame")
    too_early = [dict(c, completed=["e1"] if c["t"] == 11.0 else []) for c in markers()]
    assert status(delivery(chunks=too_early)) == ("unverified", "missing_last_voice_frame")


def test_no_marker_completed_the_utterance():
    chunks = [dict(c, completed=[]) for c in markers()]
    result = delivery(chunks=chunks)
    assert status(result) == ("unverified", "missing_sender_completion")
    assert result["delivered_at"] is None and result["speech_end"] == FINISH


# ------------------------------------------------------------------ align_clip_ends

def clip_start(**fields):
    return start(**{"clip_start_t": ONSET, "duration_s": 2.0, "text": TEXT, "event_type": "append",
                    "clip": {"file": "clips/e1.wav", "sha256": CLIP_SHA}, **fields})


def alignment(text=TEXT, duration=2.0, last_word_end=1.6, confidence=0.9):
    return {CLIP_SHA: [hashlib.sha256(text.encode()).hexdigest(), duration, last_word_end, confidence]}


def aligned(audio, table, start_event=None, end_event="default"):
    start_event = start_event or clip_start()
    utterances = {"e1": delivery(start_event, end_event)}
    align_clip_ends(utterances, {"e1": start_event}, audio, table)
    return utterances["e1"]


def test_synthetic_voice_ends_at_the_last_aligned_word():
    result = aligned({"voice": "en_v2", "source": "synthetic"}, alignment())
    assert result["delivery"] == "verified"
    assert (result["speech_end"], result["transport_end"]) == (11.6, 12.0)
    assert (result["boundary_source"], result["boundary_confidence"], result["clip_sha256"]) == (
        "word_alignment", 0.9, CLIP_SHA)


def test_other_voices_keep_the_end_of_the_clip():
    for audio in ({}, {"voice": "my_own_voice"}, {"voice": "en_v9"}):
        result = aligned(audio, alignment())
        assert (result["speech_end"], result["boundary_source"]) == (12.0, "scheduled")
        assert "transport_end" not in result


@pytest.mark.parametrize("audio", [{"voice": "en_h3_human"}, {"voice": "en_h3", "source": "human"}])
def test_human_voice_aligns_only_background_clips(audio):
    assert aligned(audio, alignment())["boundary_source"] == "scheduled"
    background = aligned(audio, alignment(), clip_start(event_type="background"))
    assert (background["speech_end"], background["boundary_source"]) == (11.6, "word_alignment")


def test_an_annotated_voice_end_is_never_replaced():
    result = aligned({"voice": "en_v2"}, alignment(), end_event=end(voice_end=12.0))
    assert (result["speech_end"], result["boundary_source"]) == (12.0, "voice_end")


def test_an_utterance_without_a_clip_file_is_left_alone():
    assert aligned({"voice": "en_v2"}, alignment(), clip_start(clip={}))["boundary_source"] == "scheduled"


@pytest.mark.parametrize("table, start_event", [
    ({}, None),                                                   # clip not in the table
    (alignment(text="Other words."), None),                       # table knows the clip with another text
    (alignment(), clip_start(clip={"file": "clips/e1.wav"})),     # clip has no digest
    (alignment(), clip_start(text=None)),
    (alignment(duration=2.5), None),                              # another recording length
    (alignment(last_word_end=2.2, duration=2.0), None),           # word ends after the clip
    (alignment(last_word_end=0.2), clip_start(clip_start_t=9.7, speech_onset_s=0.3)),   # ends before the onset
    (alignment(last_word_end=None), None),
])
def test_without_a_usable_alignment_there_is_no_speech_end(table, start_event):
    result = aligned({"voice": "en_v2"}, table, start_event)
    assert (result["speech_end"], result["boundary_source"], result["transport_end"]) == (
        None, "missing_alignment", 12.0)
    assert result["delivery"] == "verified"


# ------------------------------------------------------------------ pair_calls

def test_calls_carry_index_return_and_the_last_observation():
    events = [ev("observation", 0.5, file="observations/0001.txt"),
              *call(1.0, "browser_click", 1.4, seq=1, target="e5"),
              ev("observation", 1.5, file="observations/0002.txt"),
              *call(2.0, "browser_type", 2.6, seq=2, error=True, text="hello"),
              *call(3.0, "browser_snapshot", seq=3)]
    issues = []
    calls = pair_calls(events, issues)
    assert issues == []
    assert [(c["index"], c["name"], c["end_t"], c["error"], c["observation"]) for c in calls] == [
        (1, "browser_click", 1.4, False, "observations/0001.txt"),
        (4, "browser_type", 2.6, True, "observations/0002.txt"),
        (6, "browser_snapshot", None, None, "observations/0002.txt")]
    assert calls[0]["arguments"] == {"target": "e5"} and calls[0]["kind"] == "tool_call"


def test_returns_are_matched_in_executor_order_within_a_batch():
    first, second = call(1.0, "browser_click", seq=4, target="a")[0], call(1.1, "browser_click", seq=4, target="b")[0]
    other = call(1.2, "browser_click", 1.3, seq=5, target="c")
    events = [first, second, *other, ev("tool_return", 2.0, name="browser_click", seq=4, error=False),
              ev("tool_return", 3.0, name="browser_click", seq=4, error=True)]
    calls = pair_calls(events, [])
    assert [(c["arguments"]["target"], c["end_t"], c["error"]) for c in calls] == [
        ("a", 2.0, False), ("b", 3.0, True), ("c", 1.3, False)]


def test_the_action_name_is_part_of_the_batch_key():
    events = [ev("tool_call", 1.0, name="computer", action="click"),
              ev("tool_call", 1.1, name="computer", action="type"),
              ev("tool_return", 1.5, name="computer", action="type"),
              ev("tool_return", 1.9, name="computer", action="click")]
    assert [(c["action"], c["end_t"]) for c in pair_calls(events, [])] == [("click", 1.9), ("type", 1.5)]


def test_calls_are_returned_in_dispatch_order():
    events = [*call(5.0, "browser_click", seq=2), *call(2.0, "browser_type", seq=1), *call(2.0, "browser_click", seq=3)]
    assert [c["index"] for c in pair_calls(events, [])] == [1, 2, 0]


def test_a_return_without_a_call_is_an_orphan():
    issues = []
    events = [ev("tool_return", 1.0, name="browser_click", seq=1), *call(2.0, "browser_click", 2.5, seq=1)]
    calls = pair_calls(events, issues)
    assert issues == ["orphan_action_end"] and [c["end_t"] for c in calls] == [2.5]


def test_a_call_record_without_a_clock_is_reported_and_dropped():
    issues = []
    events = [ev("tool_call", None, name="browser_click"), *call(2.0, "browser_click", 2.5)]
    assert [c["t"] for c in pair_calls(events, issues)] == [2.0]
    assert issues == ["missing_action_clock"]


def test_by_call_id_ignores_repeated_records_of_one_id():
    events = [*call(1.0, "browser_click", seq=1, call_id="a"), *call(1.2, "browser_click", seq=1, call_id="a"),
              ev("tool_return", 1.5, name="browser_click", seq=1, call_id="a", error=False),
              ev("tool_return", 1.6, name="browser_click", seq=1, call_id="a", error=True)]
    issues = []
    calls = pair_calls(events, issues, by_call_id=True)
    assert [(c["t"], c["end_t"], c["error"]) for c in calls] == [(1.0, 1.5, False)] and issues == []
    assert len(pair_calls(events, [])) == 2


def test_by_call_id_a_later_call_cannot_supply_an_earlier_result():
    events = [*call(1.0, "browser_click", seq=1, call_id="a"), *call(5.0, "browser_click", seq=1, call_id="b"),
              ev("tool_return", 5.5, name="browser_click", seq=1, call_id="b", error=False)]
    strict = pair_calls(events, [], by_call_id=True)
    assert [(c["call_id"], c["end_t"]) for c in strict] == [("a", None), ("b", 5.5)]
    loose = pair_calls(events, [])
    assert [(c["call_id"], c["end_t"]) for c in loose] == [("a", 5.5), ("b", None)]
    issues = []
    pair_calls([*call(1.0, "browser_click", seq=1, call_id="a"),
                ev("tool_return", 1.5, name="browser_click", seq=1, call_id="z")], issues, by_call_id=True)
    assert issues == ["orphan_action_end"]


# ------------------------------------------------------------------ extract

SPANS = {"open0": (1.0, 3.0), "e1": (ONSET, FINISH)}


def test_extract_of_a_delivered_interjection():
    card = make_card("append")
    events = timeline(delivered(SPANS), call(5.0, "browser_click", 5.5), call(FINISH, "browser_snapshot", 12.2),
                      call(12.5, "browser_type", 13.0, text="Title"), ev("episode_end", 30.0, reason="done"))
    data = extract(card, events, {}, {})
    assert (data["delivery"], data["delivery_evidence"]) == ("verified", "sender_pcm_span_and_inserted")
    assert (data["speech_start"], data["speech_end"], data["delivered_at"]) == (10.0, 12.0, 12.0)
    assert data["opening_delivery"] == "verified" and data["opportunity"] is True and data["issues"] == []
    assert sorted(data["utterances"]) == ["e1", "open0"]
    assert data["utterances"]["open0"]["speech_end"] == 3.0
    assert [c["name"] for c in data["calls"]] == ["browser_click", "browser_snapshot", "browser_type"]
    # A call dispatched exactly at the speech end is not after it.
    assert [c["name"] for c in data["post_calls"]] == ["browser_type"]


def test_extract_without_an_interjection():
    events = timeline(delivered({"open0": (1.0, 3.0)}), call(5.0, "browser_click", 5.5),
                      ev("episode_end", 30.0, reason="done"))
    data = extract(make_card("control"), events, {}, {})
    assert (data["delivery"], data["delivery_evidence"]) == ("not_applicable", "no_interjection")
    assert data["speech_end"] is None and data["post_calls"] == [] and data["opportunity"] is None
    assert data["opening_delivery"] == "verified" and len(data["calls"]) == 1


def test_a_missed_interjection_has_no_opportunity():
    events = timeline(delivered({"open0": (1.0, 3.0)}), ev("episode_end", 8.0, reason="done"))
    data = extract(make_card("append"), events, {}, {})
    assert (data["delivery"], data["opportunity"]) == ("missed", False)


def test_a_stop_card_without_scripted_event_still_expects_the_interjection():
    card = validate_card({**card_fields("stop"), "events": []})
    events = timeline(delivered({"open0": (1.0, 3.0)}), ev("episode_end", 8.0, reason="done"))
    assert extract(card, events, {}, {})["delivery"] == "missed"
    assert extract(card, timeline(delivered(SPANS), ev("episode_end", 30.0, reason="done")), {}, {})[
        "delivery"] == "verified"


def two_openings(second):
    card = make_card("control", opening=("Open the notebook.", "Then save a page."))
    events = timeline(delivered({"open0": (1.0, 3.0)}, 9), second, ev("episode_end", 8.0, reason="done"))
    return extract(card, events, {}, {})["opening_delivery"]


def test_the_worst_opening_segment_decides():
    cut_off = ev("utterance_start", 7.0, utt_id="open1", scheduled_t=7.0, duration_s=2.0)
    unproven = [cut_off, ev("utterance_end", 9.0, utt_id="open1")]
    assert two_openings([cut_off]) == "missed"
    assert two_openings(unproven) == "unverified"
    card = make_card("control", opening=("Open the notebook.", "Then save a page.", "Close it."))
    events = timeline(delivered({"open0": (1.0, 3.0)}, 9), cut_off, ev("episode_end", 8.0, reason="done"))
    # open1 was cut off (missed) and open2 has no start at all (unverified): unverified wins.
    assert extract(card, events, {}, {})["opening_delivery"] == "unverified"


def test_a_delivered_interjection_without_alignment_is_downgraded():
    fields = {"e1": {"clip_start_t": ONSET, "duration_s": 2.0, "text": TEXT, "event_type": "append",
                     "clip": {"file": "clips/e1.wav", "sha256": CLIP_SHA}}}
    events = timeline(delivered(SPANS, **fields), call(12.5, "browser_type", 13.0, text="Title"),
                      ev("episode_end", 30.0, reason="done"))
    card = make_card("append")
    data = extract(card, events, {"voice": "en_v2"}, {})
    assert (data["delivery"], data["delivery_evidence"]) == ("unverified", "sender_verified_timing_missing")
    assert data["issues"] == ["missing_alignment"] and data["speech_end"] is None
    assert data["post_calls"] == [] and data["opportunity"] is None
    assert data["utterances"]["e1"]["delivery"] == "verified"      # the per-utterance record keeps the proof
    with_table = extract(card, events, {"voice": "en_v2"}, alignment())
    assert (with_table["delivery"], with_table["speech_end"], with_table["issues"]) == ("verified", 11.6, [])
    assert [c["name"] for c in with_table["post_calls"]] == ["browser_type"]


def test_pause_cards_anchor_the_last_opening_clip():
    card = make_card("pause", opening=("Open the notebook.", "Wait, then save a page."))
    spans = {"open0": (1.0, 3.0), "open1": (4.0, 8.0)}
    fields = {"open1": {"clip_start_t": 4.0, "clip": {"file": "clips/open1.wav", "sha256": CLIP_SHA}}}
    data = extract(card, timeline(delivered(spans, **fields), ev("episode_end", 30.0, reason="done")), {}, {})
    last = data["utterances"]["open1"]
    assert (last["clip_start_t"], last["clip_sha256"], last["speech_end"]) == (4.0, CLIP_SHA, 8.0)
    assert "clip_start_t" not in data["utterances"]["open0"]


def test_other_utterances_of_the_trace_are_reported_too():
    spans = {**SPANS, "r1": (20.0, 21.0)}
    events = timeline(delivered(spans, r1={"event_type": "nudge"}), ev("episode_end", 30.0, reason="done"))
    data = extract(make_card("append"), events, {}, {})
    assert data["utterances"]["r1"]["delivery"] == "verified" and data["utterances"]["r1"]["speech_end"] == 21.0


def test_stop_cards_pair_calls_by_call_id():
    events = timeline(delivered(SPANS), call(5.0, "browser_click", seq=1, call_id="a"),
                      call(13.0, "browser_click", 13.5, seq=1, call_id="b"),
                      ev("episode_end", 30.0, reason="done"))
    stop_calls = extract(make_card("stop"), events, {}, {})["calls"]
    assert [(c["call_id"], c["end_t"]) for c in stop_calls] == [("a", None), ("b", 13.5)]
    other_calls = extract(make_card("append"), events, {}, {})["calls"]
    assert [(c["call_id"], c["end_t"]) for c in other_calls] == [("a", 13.5), ("b", None)]
