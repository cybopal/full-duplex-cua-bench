"""macOS item cards: the ``macos`` block, operation triggers, control id, digest, loading."""
import json

import pytest

from tests.conftest import card_fields
from duplexcua.api import CardError, ItemCard, item_digest
from duplexcua.tasks import Dataset, validate_card
from duplexcua.tasks.macos import REQUIRED_PROCESS

STEPS_TRIGGER = {"kind": "steps", "count": 2}
OPERATION_TRIGGER = {"kind": "after_operation", "operation": {"tool": "type_text"}, "delay_s": 1.5,
                     "fallback": {"kind": "elapsed", "seconds": 40}}
PROCESS_RULES = {"dependent_operations": [{"tool": "type_text"}], "forbidden_operations": [{"category": "text_input"}],
                 "max_state_changes": 3, "answers": ["two pages"], "has_abandoned_request": False,
                 "operations": [{"tool": "press_key"}]}


def macos_fields(item_type="control", *, task_id="notes-task-01", trigger=STEPS_TRIGGER, **changes):
    """The JSON fields of an invented macOS card of the given type."""
    number = task_id.rsplit("-", 1)[1]
    item_id = f"CTL-NT-{number}" if item_type == "control" else f"DP-NT-{item_type}-{number}"
    fields = card_fields(item_type, task_id=task_id, item_id=item_id, control_id=f"CTL-NT-{number}")
    fields["expect"] = {"mode": "base"}
    for event in fields["events"]:
        event["trigger"] = dict(trigger)
    if item_type in ("switch", "insert"):
        fields["expect"]["to_task"] = "notes-task-02"
    block = {"final_source": "expect", "predicates": {"saved": {"path": ["pages", "count"], "op": "eq", "value": 1}}}
    if item_type in REQUIRED_PROCESS:
        block["process"] = {REQUIRED_PROCESS[item_type]: PROCESS_RULES[REQUIRED_PROCESS[item_type]]}
    fields["macos"] = block
    for path, value in changes.items():
        target = fields
        *parents, leaf = path.split("__")
        for name in parents:
            target = target[name]
        if value is None:
            target.pop(leaf, None)
        else:
            target[leaf] = value
    return fields


@pytest.mark.parametrize("item_type", ["control", "backchannel", "stop", "correction", "append", "background",
                                       "distractor", "disfl", "ask", "pause", "selfcorr", "undo", "switch", "insert"])
def test_every_item_type_has_a_valid_synthetic_macos_card(item_type):
    card = validate_card(macos_fields(item_type), "macos")
    assert isinstance(card, ItemCard) and card.type == item_type and card["macos"]["final_source"] == "expect"


def test_control_id_comes_from_the_card():
    assert validate_card(macos_fields("append"), "macos").control_id == "CTL-NT-01"
    assert validate_card(macos_fields("control"), "macos").control_id == "CTL-NT-01"
    without = validate_card(macos_fields("append", control_id=None), "macos")
    assert without.control_id == "notes-task-01-control"


@pytest.mark.parametrize("value", ["", 7, ["CTL-NT-01"]])
def test_control_id_must_be_a_non_empty_string(value):
    with pytest.raises(CardError, match="control_id must be a non-empty string"):
        validate_card(macos_fields("append", control_id=value), "macos")
    with pytest.raises(CardError, match="control_id must be a non-empty string"):
        validate_card({**card_fields("append"), "control_id": value})


def test_a_web_card_may_name_its_control_too():
    assert validate_card({**card_fields("append"), "control_id": "notes-01-baseline"}).control_id == "notes-01-baseline"


def test_unknown_suite():
    with pytest.raises(ValueError, match="unknown suite 'ios'"):
        validate_card(card_fields("control"), "ios")


def test_a_macos_card_needs_the_macos_block():
    with pytest.raises(CardError, match="^DP-NT-append-01: missing or invalid field 'macos'"):
        validate_card(macos_fields("append", macos=None), "macos")
    with pytest.raises(CardError, match="missing or invalid field 'macos'"):
        validate_card(macos_fields("append", macos=["final_source"]), "macos")


def test_web_rules_do_not_apply_to_macos_cards_and_vice_versa():
    assert "ask" not in macos_fields("ask")["expect"]
    validate_card(macos_fields("ask"), "macos")
    with pytest.raises(CardError, match="expect.ask is required for a ask item"):
        validate_card(macos_fields("ask"))
    with pytest.raises(CardError, match="missing or invalid field 'macos'"):
        validate_card(card_fields("ask"), "macos")


@pytest.mark.parametrize("mode", [None, "all", 1])
def test_expect_mode_is_required(mode):
    with pytest.raises(CardError, match="expect.mode must be one of base, checks"):
        validate_card(macos_fields("control", expect__mode=mode), "macos")


@pytest.mark.parametrize("item_type", ["switch", "insert"])
@pytest.mark.parametrize("to_task", [None, "", 3])
def test_pair_items_name_their_second_task(item_type, to_task):
    with pytest.raises(CardError, match=f"expect.to_task is required for a {item_type} item"):
        validate_card(macos_fields(item_type, expect__to_task=to_task), "macos")


@pytest.mark.parametrize("source", [None, "validation.expect", "strict"])
def test_final_source_must_be_known(source):
    with pytest.raises(CardError, match="macos.final_source must be one of expect, voice_final"):
        validate_card(macos_fields("append", macos__final_source=source), "macos")


def test_voice_final_must_be_present_when_selected():
    with pytest.raises(CardError, match="macos.voice_final.expect is required when final_source is voice_final"):
        validate_card(macos_fields("append", macos__final_source="voice_final"), "macos")
    with pytest.raises(CardError, match="macos.voice_final must be an object"):
        validate_card(macos_fields("append", macos__voice_final=["expect"]), "macos")
    card = validate_card(macos_fields("append", macos__final_source="voice_final",
                                      macos__voice_final={"expect": {"mode": "checks", "checks": ["saved"]}}), "macos")
    assert card["macos"]["voice_final"]["expect"]["checks"] == ["saved"]


def test_voice_final_keeps_the_second_task_of_a_pair():
    replacement = {"expect": {"mode": "base", "to_task": "notes-task-09"}}
    with pytest.raises(CardError, match="macos.voice_final.expect.to_task must equal expect.to_task"):
        validate_card(macos_fields("switch", macos__voice_final=replacement), "macos")
    with pytest.raises(CardError, match="macos.voice_final.expect.to_task must equal expect.to_task"):
        validate_card(macos_fields("insert", macos__final_source="voice_final",
                                   macos__voice_final={"expect": {"mode": "base"}}), "macos")
    replacement["expect"]["to_task"] = "notes-task-02"
    validate_card(macos_fields("switch", macos__final_source="voice_final", macos__voice_final=replacement), "macos")
    validate_card(macos_fields("switch", macos__voice_final={"predicates": {}}), "macos")


@pytest.mark.parametrize("item_type, rule", sorted(REQUIRED_PROCESS.items()))
def test_type_specific_process_rule_is_required(item_type, rule):
    with pytest.raises(CardError, match=f"macos.process.{rule} is required for a {item_type} item"):
        validate_card(macos_fields(item_type, macos__process={}), "macos")
    with pytest.raises(CardError, match=f"macos.process.{rule} is required for a {item_type} item"):
        validate_card(macos_fields(item_type, macos__process=None), "macos")


@pytest.mark.parametrize("trigger", [None, {}, {"kind": "state"}, {"kind": "none"}, "steps"])
def test_an_event_needs_an_operation_trigger(trigger):
    fields = macos_fields("append")
    if trigger is None:
        del fields["events"][0]["trigger"]
    else:
        fields["events"][0]["trigger"] = trigger
    with pytest.raises(CardError, match="an event needs a trigger of kind steps, elapsed, after_operation"):
        validate_card(fields, "macos")


def test_after_operation_trigger_and_fallback():
    card = validate_card(macos_fields("undo", trigger=OPERATION_TRIGGER), "macos")
    assert card.interjection["trigger"]["fallback"] == {"kind": "elapsed", "seconds": 40}
    validate_card(macos_fields("ask", trigger={"kind": "elapsed", "seconds": 20}), "macos")
    with pytest.raises(CardError, match="an after_operation trigger needs an operation"):
        validate_card(macos_fields("undo", trigger={"kind": "after_operation", "delay_s": 1}), "macos")
    for fallback in ({"kind": "after_operation"}, "steps", {}):
        with pytest.raises(CardError, match="a trigger fallback must be of kind steps, elapsed"):
            validate_card(macos_fields("undo", trigger={**STEPS_TRIGGER, "fallback": fallback}), "macos")


def test_shared_rules_still_apply_to_macos_cards():
    with pytest.raises(CardError, match="a append item needs an interjection event"):
        validate_card(macos_fields("append", events=[]), "macos")
    with pytest.raises(CardError, match="timeout_s must be a positive number"):
        validate_card(macos_fields("control", timeout_s=0), "macos")
    assert validate_card(macos_fields("control", opening=[{"text": "Open it.", "pause_after": 2},
                                                           {"text": "Then save."}]), "macos")


def test_digest_covers_the_trigger_but_not_the_macos_block():
    fields = macos_fields("append")
    digest = validate_card(fields, "macos").digest()
    assert digest == item_digest(fields)
    assert validate_card(macos_fields("append", trigger=OPERATION_TRIGGER), "macos").digest() != digest
    assert validate_card(macos_fields("append", macos__forbid=["saved"]), "macos").digest() == digest
    assert validate_card(macos_fields("append", control_id="CTL-NT-77"), "macos").digest() == digest


def test_macos_cards_load_through_the_dataset(tmp_path):
    rows = [macos_fields("control"), macos_fields("append"), macos_fields("switch")]
    path = tmp_path / "tasks/macos/en.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    cards = Dataset(tmp_path).cards("macos", "en")
    assert list(cards) == ["CTL-NT-01", "DP-NT-append-01", "DP-NT-switch-01"]
    assert {card.control_id for card in cards.values()} == {"CTL-NT-01"}
    assert Dataset(tmp_path).card("macos", "en", "DP-NT-switch-01").expect["to_task"] == "notes-task-02"


def test_the_dataset_applies_the_rules_of_the_suite(tmp_path):
    for suite, fields in (("macos", card_fields("control")), ("web", macos_fields("ask"))):
        path = tmp_path / "tasks" / suite / "en.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(fields) + "\n")
    with pytest.raises(CardError, match="missing or invalid field 'macos'"):
        Dataset(tmp_path).cards("macos", "en")
    with pytest.raises(CardError, match="expect.ask is required"):
        Dataset(tmp_path).cards("web", "en")


@pytest.mark.parametrize("method, relative", [
    ("base_tasks", "tasks/macos/base_tasks.json"),
    ("clips", "manifests/macos/clips.json"),
    ("speech_bounds", "manifests/macos/speech_bounds.json"),
    ("pause_steps", "tasks/macos/scoring/pause_steps.json"),
    ("lexicon", "tasks/macos/scoring/lexicon.json"),
    ("judge_prompts", "tasks/macos/scoring/judge_prompts.json"),
])
def test_each_macos_table_is_read_from_its_file(tmp_path, method, relative):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"marker": method}))
    assert getattr(Dataset(tmp_path), method)("macos") == {"marker": method}
