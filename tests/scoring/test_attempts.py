"""Failed attempts: delivery diagnostics for an item that never completed."""
import json
import os

import pytest

from tests.conftest import (INTERJECTION_TEXT, OPENING_TEXT, attempt_meta, delivered, ev, make_card, speak, timeline,
                            write_attempt)
from duplexcua.scoring.evidence import attempts
from duplexcua.scoring.evidence.attempts import AttemptMismatch

CARD = make_card("append")
SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
TEXTS = {"open0": {"text": OPENING_TEXT}, "e1": {"text": INTERJECTION_TEXT, "event_type": "append"}}


def recorded(spans=SPANS, outcome="crash", end_t=20.0, texts=TEXTS, extra=()):
    return timeline(delivered(spans, **{k: v for k, v in texts.items() if k in spans}), *extra,
                    ev("episode_end", end_t, reason=outcome))


def diagnose(directory, card=CARD, **kwargs):
    return attempts.diagnose(card, directory, **{"language": "en", "voice": "synthetic", "adapter": "demo", **kwargs})


def only(directory, card=CARD, **kwargs):
    (proof,) = diagnose(directory, card, **kwargs)
    return proof["delivery"], proof["reason"]


def test_no_attempts(tmp_path):
    assert attempts.attempt_directories(tmp_path) == [] and diagnose(tmp_path) == []
    assert attempts.last_verified_trace(tmp_path, []) is None


def test_attempt_directories_are_in_attempt_order(tmp_path):
    for name in ("10", "2", "1", "notes", "3a"):
        (tmp_path / "attempts" / name).mkdir(parents=True)
    (tmp_path / "attempts" / "4").write_text("a file, not an attempt")
    assert [d.name for d in attempts.attempt_directories(tmp_path)] == ["1", "2", "10"]


def test_verified_consensus_gives_the_newest_trace(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded())
    write_attempt(tmp_path, 2, CARD, events=recorded(end_t=25.0))
    proofs = diagnose(tmp_path)
    assert [(p["attempt"], p["delivery"], p["reason"]) for p in proofs] == [
        (1, "verified", "sender_pcm_span_and_inserted"), (2, "verified", "sender_pcm_span_and_inserted")]
    assert all(len(p["trace_sha256"]) == 64 for p in proofs) and proofs[0]["trace_sha256"] != proofs[1]["trace_sha256"]
    latest, trace = attempts.last_verified_trace(tmp_path, proofs)
    assert latest is proofs[1] and trace.events[-1] == ev("episode_end", 25.0, reason="crash")
    assert trace.header.item_id == CARD.item_id


def test_an_attempt_without_trace_is_incomplete(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded())
    write_attempt(tmp_path, 2, CARD)
    proofs = diagnose(tmp_path)
    assert proofs[1] == {"attempt": 2, "delivery": "unverified", "reason": "incomplete_attempt"}
    assert proofs[0]["delivery"] == "verified"
    assert attempts.last_verified_trace(tmp_path, proofs) is None


def test_an_attempt_with_a_trace_but_no_metadata_is_incomplete(tmp_path):
    folder = write_attempt(tmp_path, 1, CARD, events=recorded())
    (folder / "meta.json").unlink()
    assert only(tmp_path) == ("unverified", "incomplete_attempt")


def test_interjection_never_played_is_missed(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded({"open0": (1.0, 3.0)}, end_t=8.0))
    assert only(tmp_path) == ("missed", "no_utterance_before_episode_end")


def test_card_without_interjection(tmp_path):
    card = make_card("control")
    write_attempt(tmp_path, 1, card, events=recorded({"open0": (1.0, 3.0)}))
    assert only(tmp_path, card) == ("not_applicable", "no_interjection")


@pytest.mark.parametrize("failure", [
    {"item_id": "notes-02-A-append", "outcome": "crash", "reasons": ["adapter crashed"]},
    {"item_id": CARD.item_id, "outcome": "crash"}])
def test_failure_record_of_another_item_or_without_reasons(tmp_path, failure):
    write_attempt(tmp_path, 1, CARD, events=recorded(), failure=failure)
    with pytest.raises(AttemptMismatch, match="identity mismatch"):
        diagnose(tmp_path)


@pytest.mark.parametrize("change", [
    {"item_digest": "0" * 64}, {"task_id": "notes-02"}, {"end_reason": "timeout"}, {"language": "zh"},
    {"item_language": "zh"}, {"audio": {"source": "human"}}, {"adapter": "other"}])
def test_attempt_recorded_for_another_card_or_setup(tmp_path, change):
    write_attempt(tmp_path, 1, CARD, events=recorded(), meta=attempt_meta(CARD, "crash", **change))
    with pytest.raises(AttemptMismatch, match="card or adapter mismatch"):
        diagnose(tmp_path)


def test_identity_follows_the_run(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded(),
                  meta=attempt_meta(CARD, "crash", audio={"source": "human"}, adapter="other"))
    assert only(tmp_path, voice="human", adapter="other")[0] == "verified"
    with pytest.raises(AttemptMismatch):
        diagnose(tmp_path, voice="human")


def test_a_missing_voice_source_means_the_default_voice(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded(), meta=attempt_meta(CARD, "crash", audio={}))
    assert only(tmp_path)[0] == "verified"
    with pytest.raises(AttemptMismatch):
        diagnose(tmp_path, voice="human")


@pytest.mark.parametrize("texts", [
    {**TEXTS, "open0": {"text": "Open something else."}},
    {**TEXTS, "open0": {}},
])
def test_opening_that_is_not_the_cards(tmp_path, texts):
    write_attempt(tmp_path, 1, CARD, events=recorded(texts=texts))
    with pytest.raises(AttemptMismatch, match="opening mismatch"):
        diagnose(tmp_path)


def test_an_opening_segment_the_card_does_not_have(tmp_path):
    spans = {**SPANS, "open1": (4.0, 5.0)}
    write_attempt(tmp_path, 1, CARD, events=recorded(spans, texts={**TEXTS, "open1": {"text": OPENING_TEXT}}))
    with pytest.raises(AttemptMismatch, match="opening mismatch"):
        diagnose(tmp_path)


@pytest.mark.parametrize("fields", [{"text": "Say something else.", "event_type": "append"},
                                    {"text": INTERJECTION_TEXT, "event_type": "correction"},
                                    {"text": INTERJECTION_TEXT, "event_type": "append", "event_id": "e2"}])
def test_interjection_that_is_not_the_cards(tmp_path, fields):
    write_attempt(tmp_path, 1, CARD, events=recorded(texts={**TEXTS, "e1": fields}))
    with pytest.raises(AttemptMismatch, match="utterance mismatch"):
        diagnose(tmp_path)


def test_episode_end_must_agree_with_the_failure_record(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded(outcome="timeout"))
    write_attempt(tmp_path, 2, CARD, events=recorded()[:-1])
    write_attempt(tmp_path, 3, CARD, events=recorded() + [ev("episode_end", 21.0, reason="crash")])
    assert [(p["delivery"], p["reason"]) for p in diagnose(tmp_path)] == [
        ("unverified", "missing_or_conflicting_end")] * 3


def test_duplicate_interjection_records(tmp_path):
    again = speak("e1", 14.0, 15.0, text=INTERJECTION_TEXT, event_type="append")
    write_attempt(tmp_path, 1, CARD, events=recorded(extra=again[:1]))
    write_attempt(tmp_path, 2, CARD, events=recorded(extra=again[1:]))
    assert [(p["delivery"], p["reason"]) for p in diagnose(tmp_path)] == [("unverified", "duplicate_utterance")] * 2


def test_interjection_events_after_the_episode_end(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded(end_t=11.0))
    assert only(tmp_path) == ("unverified", "events_after_episode_end")


def test_last_verified_trace_needs_every_attempt_verified(tmp_path):
    write_attempt(tmp_path, 1, CARD, events=recorded({"open0": (1.0, 3.0)}, end_t=8.0))
    write_attempt(tmp_path, 2, CARD, events=recorded())
    proofs = diagnose(tmp_path)
    assert [p["delivery"] for p in proofs] == ["missed", "verified"]
    assert attempts.last_verified_trace(tmp_path, proofs) is None


def test_a_trace_changed_after_the_diagnosis_is_rejected(tmp_path):
    folder = write_attempt(tmp_path, 1, CARD, events=recorded())
    proofs = diagnose(tmp_path)
    with (folder / "trace.jsonl").open("a") as stream:
        stream.write(json.dumps(ev("x.demo.late", 30.0)) + "\n")
    with pytest.raises(ValueError, match="trace changed"):
        attempts.last_verified_trace(tmp_path, proofs)


def test_symlinked_evidence_is_refused(tmp_path):
    folder = write_attempt(tmp_path, 1, CARD, events=recorded())
    real = tmp_path / "elsewhere.json"
    os.replace(folder / "failure.json", real)
    (folder / "failure.json").symlink_to(real)
    with pytest.raises(ValueError, match="symlinked failure evidence"):
        diagnose(tmp_path)
