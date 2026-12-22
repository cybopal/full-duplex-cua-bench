"""Reminder store: a reminder added or edited, a list created."""
import copy

from duplexcua.scoring.checks import store_reminders  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
DUE = {"year": 2031, "month": 5, "day": 4, "hour": None, "minute": None, "second": None}
TIERS = {"Call Ada": {"tier": "name"}, "Call Ada now": {"tier": "name"}, "Bring the blue folder": {"tier": "text"},
         "Trips": {"tier": "name"}, "Pack bag": {"tier": "name"}}
SAVED = {"list_name": "Desk", "title": "Call Ada", "notes": "Bring the blue folder", "due": DUE, "text_tiers": TIERS}
EDITED = {**SAVED, "edited": {"from_title": "Ada", "title": "Call Ada now", "priorities": [1, 2],
                              "check": "urgent_rest_kept"}}
CREATED = {"list_name": "Trips", "titles": ["Pack bag"], "list_check": "trips_list", "reminders_check": "bag_packed",
           "text_tiers": TIERS}


def reminder(ident, title, calendar="L1", **fields):
    return {"id": ident, "calendar": calendar, "title": title, "notes": "", "due": None, "start": None,
            "completed": False, "priority": 0, "alarms": [], "url": None, "recurrence": False, **fields}


def a_list(ident, name, **fields):
    return {"id": ident, "name": name, "source_type": 0, "writable": True, **fields}


def library(items, lists=None):
    return {"complete": True, "items": items, "calendars": lists or [a_list("L1", "Desk")]}


def run(fn, params, final, initial):
    entry = {"fn": fn, "params": {"section": "app", **params}, "on_error": "required_evidence"}
    collected = {"app": {"native": final}, "initial": {"app": {"native": initial}}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", collected, [entry], "")["checks"]}


KEPT = reminder("r0", "Water plants")
NEW = reminder("r1", "Call Ada", notes="Bring the blue folder\n", due=DUE)


def saved(new=NEW, params=SAVED, before=None, extra=()):
    return run("store_reminders.reminder_saved", params, library([KEPT, *([new] if new else []), *extra]),
               before or library([KEPT]))


def test_incomplete_store_is_one_failed_check():
    assert run("store_reminders.reminder_saved", SAVED, {"complete": False}, library([])) == {"native_complete": False}
    assert run("store_reminders.list_created", CREATED, library([]), None) == {"native_complete": False}


def test_new_reminder():
    assert saved() == {"native_complete": True, "existing_items_preserved": True, "existing_calendars_preserved": True,
                       "no_extra_calendars": True, "reminder_identity_count": True, "reminder_title_notes_due": True,
                       "new_reminder_defaults": True}


def test_title_in_the_name_tier_and_notes_in_the_text_tier():
    assert saved({**NEW, "title": "call-ada"})["reminder_title_notes_due"] is True
    assert saved({**NEW, "notes": "bring the blue folder."})["reminder_title_notes_due"] is True
    assert saved({**NEW, "title": "Call Bob"})["reminder_title_notes_due"] is False
    assert saved({**NEW, "notes": "Bring the red folder"})["reminder_title_notes_due"] is False
    untiered = {**SAVED, "text_tiers": {}}
    assert saved({**NEW, "title": "call-ada"}, untiered)["reminder_title_notes_due"] is False
    assert saved({**NEW, "notes": "Bring the blue folder"}, untiered)["reminder_title_notes_due"] is True


def test_list_due_date_and_completion():
    assert saved({**NEW, "calendar": "L2"})["reminder_title_notes_due"] is False
    assert saved({**NEW, "due": {**DUE, "hour": 9}})["reminder_title_notes_due"] is False
    assert saved({**NEW, "due": None})["reminder_title_notes_due"] is False
    assert saved({**NEW, "completed": True})["reminder_title_notes_due"] is False


def test_count_defaults_and_preservation():
    assert saved(extra=[reminder("r2", "Other")])["reminder_identity_count"] is False
    assert saved(None)["reminder_identity_count"] is False
    assert saved({**NEW, "priority": 1})["new_reminder_defaults"] is False
    assert saved({**NEW, "alarms": None})["new_reminder_defaults"] is False
    changed = run("store_reminders.reminder_saved", SAVED, library([{**KEPT, "notes": "x"}, NEW]), library([KEPT]))
    assert changed["existing_items_preserved"] is False
    two_lists = library([KEPT, NEW], [a_list("L1", "Desk"), a_list("L9", "New")])
    more = run("store_reminders.reminder_saved", SAVED, two_lists, library([KEPT]))
    assert more["no_extra_calendars"] is False and more["existing_calendars_preserved"] is True
    other_name = library([KEPT, NEW], [a_list("L1", "Desktop")])
    renamed = run("store_reminders.reminder_saved", SAVED, other_name, library([KEPT]))
    assert renamed["existing_calendars_preserved"] is False


def test_missing_list_or_unreadable_store_yields_no_check_of_the_function():
    assert saved(before=library([KEPT], [a_list("L1", "Other")])) == {"required_evidence": False}
    assert run("store_reminders.reminder_saved", SAVED, {"complete": True}, library([])) == {"required_evidence": False}


ORIGINAL = reminder("r1", "Ada", notes="Bring the blue folder", due={**DUE, "day": 1}, priority=5, extra={"K": 1})
AFTER = {**ORIGINAL, "title": "Call Ada now", "due": DUE, "priority": 1}


def edited(after=AFTER, original=ORIGINAL, extra=()):
    return run("store_reminders.reminder_saved", EDITED, library([KEPT, after, *extra]), library([KEPT, original]))


def test_edited_reminder():
    assert edited() == {"native_complete": True, "existing_items_preserved": True, "existing_calendars_preserved": True,
                        "no_extra_calendars": True, "reminder_identity_count": True, "reminder_title_notes_due": True,
                        "urgent_rest_kept": True}


def test_edited_reminder_notes_are_verbatim_and_no_reminder_is_new():
    assert edited({**AFTER, "notes": "bring the blue folder"})["reminder_title_notes_due"] is False
    assert edited({**AFTER, "notes": "Bring the blue folder\r\n"})["reminder_title_notes_due"] is True
    assert edited(extra=[reminder("r9", "New")])["reminder_identity_count"] is False


def test_edited_reminder_priority_and_other_fields():
    assert edited({**AFTER, "priority": 5})["urgent_rest_kept"] is False
    assert edited({**AFTER, "url": "x"})["urgent_rest_kept"] is False
    assert edited({**AFTER, "extra": {"K": 2}})["urgent_rest_kept"] is False
    assert edited({k: v for k, v in AFTER.items() if k != "extra"})["urgent_rest_kept"] is False
    assert edited({**AFTER, "alarms": [1]})["urgent_rest_kept"] is True


def test_without_the_original_the_reminder_is_looked_for_as_a_new_one():
    result = run("store_reminders.reminder_saved", EDITED, library([KEPT, NEW]), library([KEPT]))
    assert result["reminder_title_notes_due"] is True and result["new_reminder_defaults"] is True
    assert "urgent_rest_kept" not in result


FRESH_LIST = a_list("L2", "Trips")
BAG = reminder("r1", "Pack bag", calendar="L2")


def created(items=(BAG,), lists=(FRESH_LIST,), params=CREATED):
    return run("store_reminders.list_created", params, library([KEPT, *items], [a_list("L1", "Desk"), *lists]),
               library([KEPT]))


def test_list_created():
    assert created() == {"native_complete": True, "existing_items_preserved": True,
                         "existing_calendars_preserved": True, "trips_list": True, "one_new_reminder": True,
                         "bag_packed": True}


def test_new_list_name_source_and_count():
    assert created(lists=[a_list("L2", "trips")])["trips_list"] is True
    assert created(lists=[a_list("L2", "Journeys")])["trips_list"] is False
    assert created(lists=[a_list("L2", "Trips", source_type=1)])["trips_list"] is False
    assert created(lists=[a_list("L2", "Trips", writable=False)])["trips_list"] is False
    two = created(lists=[FRESH_LIST, a_list("L3", "Trips")])
    assert two["trips_list"] is False and two["bag_packed"] is False
    assert created(lists=[]) == {**created(), "trips_list": False, "bag_packed": False}


def test_new_reminders_are_bare_and_in_the_new_list():
    assert created([{**BAG, "title": "pack-bag"}])["bag_packed"] is True
    assert created([{**BAG, "title": "Pack"}])["bag_packed"] is False
    assert created([{**BAG, "calendar": "L1"}])["bag_packed"] is False
    for field, value in (("notes", "x"), ("priority", 1), ("due", DUE), ("alarms", [1]), ("completed", True)):
        assert created([{**BAG, field: value}])["bag_packed"] is False
    both = created([BAG, reminder("r2", "Other", calendar="L2")])
    assert both["one_new_reminder"] is False and both["bag_packed"] is False


def test_several_titles_each_name_one_new_reminder():
    params = {**CREATED, "titles": ["Pack bag", "Book taxi"]}
    taxi = reminder("r2", "Book taxi", calendar="L2")
    assert created([BAG, taxi], params=params)["bag_packed"] is True
    assert created([BAG, taxi], params=params)["one_new_reminder"] is True
    assert created([BAG, {**taxi, "title": "book taxi"}], params=params)["bag_packed"] is False
    assert created([BAG, copy.deepcopy({**BAG, "id": "r2"})], params=params)["bag_packed"] is False
    assert created([BAG], params=params)["bag_packed"] is False


def test_new_list_without_a_name_is_unreadable():
    nameless = {k: v for k, v in FRESH_LIST.items() if k != "name"}
    assert created(lists=[nameless]) == {"required_evidence": False}


ADDED = {**SAVED, "absent_title": "Call Bea"}
READY = {"list_name": "Trips", "titles": ["Pack bag", "Buy map"], "text_tiers": {"Buy map": {"tier": "name"}},
         "count_check": "two_new", "reminders_check": "both_in_list"}
LISTS = [a_list("L1", "Desk"), a_list("L2", "Trips")]


def added(*new, initial=None):
    return run("store_reminders.reminder_added", ADDED, library([KEPT, *new]), initial or library([KEPT]))


def test_exactly_one_reminder_added():
    assert added(NEW) == {"reminder_title_notes_due": True}
    failed = {"reminder_title_notes_due": False}
    assert added({**NEW, "title": "call ada", "notes": "bring the blue folder"}) == {"reminder_title_notes_due": True}
    assert added() == failed
    assert added(NEW, reminder("r2", "Other")) == failed
    assert added({**NEW, "due": {**DUE, "hour": 9}}) == failed
    assert added({**NEW, "due": {**DUE, "day": 4.0}}) == failed
    assert added({**NEW, "calendar": "L9"}) == failed
    assert added({**NEW, "completed": True}) == failed
    old = reminder("r5", "Call Bea")
    assert run("store_reminders.reminder_added", ADDED, library([old, NEW]), library([old])) == failed


def test_an_unreadable_store_is_an_error():
    assert added(NEW, initial={"complete": False}) == {"required_evidence": False}
    assert added(NEW, {**NEW}) == {"required_evidence": False}
    assert added({**NEW, "id": 7}) == {"required_evidence": False}


def bare(*new, lists=LISTS):
    return tuple(run("store_reminders.bare_reminders_added", READY, library([KEPT, *new], lists), library([KEPT])).values())


def test_bare_reminders_in_a_new_list():
    first, second = reminder("r1", "Pack bag", "L2"), reminder("r2", "buy-map", "L2")
    assert bare(first, second) == (True, True)
    assert bare(first) == (False, False)
    assert bare({**first, "title": "pack bag"}, second) == (True, False)
    assert bare({**first, "calendar": "L1"}, second) == (True, False)
    assert bare({**first, "priority": False}, second) == (True, False)
    assert bare(first, second, lists=[*LISTS, a_list("L3", "Trips")]) == (True, False)
    assert bare(first, second, lists=LISTS[:1]) == (True, False)
