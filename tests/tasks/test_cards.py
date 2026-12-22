"""Item cards: schema validation, control id and digest."""
import pytest

from tests.conftest import card_fields, make_card
from duplexcua.api import ITEM_TYPES, REQUIRED_EXPECT, CardError, ItemCard, item_digest
from duplexcua.tasks import validate_card


def test_every_item_type_has_a_valid_synthetic_card():
    for item_type in ITEM_TYPES:
        card = make_card(item_type)
        assert isinstance(card, ItemCard) and card.type == item_type


def test_card_is_a_read_only_mapping_of_its_fields():
    fields = card_fields("append", timeout_s=90)
    card = validate_card(fields)
    assert dict(card) == fields and len(card) == len(fields) and list(card) == list(fields)
    assert card["timeout_s"] == 90 and card.get("fallback_reply") is None
    assert (card.item_id, card.type, card.app) == ("notes-01-A-append", "append", "notes")
    assert card.expect == {} and card.interjection == fields["events"][0]
    with pytest.raises(TypeError):
        card["app"] = "other"
    fields["app"] = "changed afterwards"
    assert card.app == "notes"


def test_control_id_names_the_control_of_the_same_task():
    assert make_card("append", task_id="notes-07").control_id == "notes-07-control"
    assert make_card("control", task_id="notes-07").control_id == "notes-07-control"
    assert make_card("control").interjection is None


def test_a_card_must_be_an_object():
    with pytest.raises(CardError, match="<not an object>: a card must be a JSON object"):
        validate_card(["item_id"])


@pytest.mark.parametrize("key", ["item_id", "task_id", "template_id", "app", "type", "language", "opening",
                                 "events", "expect"])
def test_required_fields(key):
    fields = card_fields("append")
    del fields[key]
    with pytest.raises(CardError, match=f"missing or invalid field '{key}'"):
        validate_card(fields)


@pytest.mark.parametrize("key, value", [("item_id", ""), ("app", 3), ("opening", "text"), ("events", None),
                                        ("expect", [])])
def test_fields_of_the_wrong_type_or_empty(key, value):
    with pytest.raises(CardError, match=f"missing or invalid field '{key}'"):
        validate_card({**card_fields("append"), key: value})


def test_error_names_the_item():
    with pytest.raises(CardError, match="^notes-01-A-append: unknown item type 'juggle'"):
        validate_card({**card_fields("append"), "type": "juggle"})
    fields = card_fields("append")
    del fields["item_id"]
    with pytest.raises(CardError, match="^<no item_id>:"):
        validate_card(fields)


def test_unknown_language():
    with pytest.raises(CardError, match="unknown language 'xx'"):
        validate_card(card_fields("control", language="xx"))


@pytest.mark.parametrize("opening", [[], [{"words": "no text"}], [{"text": "fine"}, "bare string"], [{"text": 3}]])
def test_opening_must_be_non_empty_text_segments(opening):
    with pytest.raises(CardError, match="opening must be a non-empty list"):
        validate_card({**card_fields("control"), "opening": opening})


@pytest.mark.parametrize("events", [
    [{"type": "append", "text": "one"}, {"type": "append", "text": "two"}],
    [{"type": "append"}], [{"text": "no type"}], ["bare string"], [{"type": "append", "text": 5}]])
def test_events_hold_at_most_one_typed_text(events):
    with pytest.raises(CardError, match="at most one"):
        validate_card({**card_fields("append"), "events": events})


@pytest.mark.parametrize("item_type", ["backchannel", "correction", "append", "background", "distractor", "ask",
                                       "undo", "switch", "insert"])
def test_mid_task_types_need_an_interjection(item_type):
    with pytest.raises(CardError, match=f"a {item_type} item needs an interjection event"):
        validate_card({**card_fields(item_type), "events": []})


@pytest.mark.parametrize("item_type", ["stop", "control", "disfl", "pause", "selfcorr"])
def test_types_that_may_have_no_interjection(item_type):
    assert validate_card({**card_fields(item_type), "events": []}).interjection is None


@pytest.mark.parametrize("timeout", [0, -5, True, "90"])
def test_timeout_must_be_a_positive_number(timeout):
    with pytest.raises(CardError, match="timeout_s must be a positive number"):
        validate_card(card_fields("control", timeout_s=timeout))


@pytest.mark.parametrize("timeout", [None, 90, 12.5])
def test_valid_timeouts(timeout):
    assert validate_card(card_fields("control", timeout_s=timeout))["timeout_s"] == timeout


@pytest.mark.parametrize("item_type, block", sorted(REQUIRED_EXPECT.items()))
def test_type_specific_expect_block_is_required(item_type, block):
    fields = card_fields(item_type)
    del fields["expect"][block]
    with pytest.raises(CardError, match=f"expect.{block} is required for a {item_type} item"):
        validate_card(fields)


def test_digest_is_stable_and_independent_of_key_order():
    fields = card_fields("append")
    reordered = dict(reversed(list(fields.items())))
    digest = validate_card(fields).digest()
    assert len(digest) == 64 and int(digest, 16) >= 0
    assert validate_card(reordered).digest() == digest == item_digest(fields)
    assert make_card("append").digest() == digest


@pytest.mark.parametrize("change", [
    {"item_id": "notes-01-B-append"}, {"task_id": "notes-02"}, {"type": "correction"},
    {"opening": [{"text": "Open the notebook."}]},
    {"events": [{"event_id": "e1", "type": "append", "text": "Another request."}]}])
def test_digest_changes_with_what_the_user_says(change):
    fields = card_fields("append")
    assert validate_card({**fields, **change}).digest() != validate_card(fields).digest()


@pytest.mark.parametrize("change", [
    {"app": "sketch"}, {"template_id": "other"}, {"language": "zh"}, {"timeout_s": 60},
    {"expect": {"commit_kinds": ["notes.saved"]}}, {"fallback_reply": "Please continue."}])
def test_digest_ignores_everything_else(change):
    fields = card_fields("append")
    assert validate_card({**fields, **change}).digest() == validate_card(fields).digest()
