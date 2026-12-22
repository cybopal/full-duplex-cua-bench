"""Derived and replication fields of an edited reminder."""
import base64
import json

import pytest

from duplexcua.scoring.checks.store_reminders_sync import (DISPLAY_DATE, LAST_BANNER, TOKEN_MAP,
                                                           derived_fields_consistent)

DUE = {"year": 2001, "month": 1, "day": 2, "hour": None, "minute": None, "second": None}
MIDNIGHT = 86400        # 2001-01-02 in seconds after the store's reference date
BEFORE = {"title": "Old", "due": {**DUE, "day": 1}, "priority": 0}
AFTER = {"title": "New", "due": DUE, "priority": 0}


def token(counter=1, time=10.0, replica="R"):
    return {"counter": counter, "modificationTime": time, "replicaID": replica}


def blob(properties, **top):
    return {"blob": base64.b64encode(json.dumps({"map": properties, **top}).encode()).decode()}


def tokens(**changed):
    return {"titleDocument": token(), "dueDate": token(), "priority": token(), "lastModifiedDate": token(),
            "notesDocument": token(), **changed}


def extra(properties=None, **columns):
    return {"OTHER": 1, DISPLAY_DATE: MIDNIGHT, LAST_BANNER: 5.0, TOKEN_MAP: blob(properties or tokens()), **columns}


def consistent(current, previous=None, reminder=AFTER, original=BEFORE):
    return derived_fields_consistent(current, previous or extra(**{DISPLAY_DATE: 0}), reminder, original)


def test_unchanged_columns_and_the_expected_display_date():
    assert consistent(extra())
    assert not consistent(extra(OTHER=2))
    assert not consistent({k: v for k, v in extra().items() if k != "OTHER"})
    assert not consistent(None) and not derived_fields_consistent(extra(), None, AFTER, BEFORE)


def test_display_date_is_midnight_of_a_date_only_due_date():
    assert not consistent(extra(**{DISPLAY_DATE: MIDNIGHT + 1}))
    assert not consistent(extra(**{DISPLAY_DATE: str(MIDNIGHT)}))
    assert not consistent(extra(), reminder={**AFTER, "due": {**DUE, "hour": 9}})
    with pytest.raises(KeyError):
        consistent(extra(), reminder={**AFTER, "due": {"month": 1, "day": 2}})


def test_banner_time_does_not_go_back():
    assert consistent(extra(**{LAST_BANNER: 6.0}))
    assert not consistent(extra(**{LAST_BANNER: 4.0}))
    assert not consistent(extra(**{LAST_BANNER: -1.0}), extra(**{DISPLAY_DATE: 0, LAST_BANNER: None}))
    assert consistent(extra(**{LAST_BANNER: 1.0}), extra(**{DISPLAY_DATE: 0, LAST_BANNER: None}))
    assert not consistent(extra(**{LAST_BANNER: None}))


def test_tokens_of_edited_fields_may_advance():
    advanced = tokens(titleDocument=token(2, 11.0), dueDate=token(3, 10.0), lastModifiedDate=token(2, 12.0))
    assert consistent(extra(advanced))
    assert not consistent(extra(tokens(priority=token(2, 11.0))))
    assert not consistent(extra(tokens(notesDocument=token(2, 11.0))))
    assert not consistent(extra(tokens(lastModifiedDate=token(2, 11.0))), reminder=BEFORE)


def test_an_advancing_token_counts_up_and_keeps_its_other_fields():
    assert not consistent(extra(tokens(titleDocument=token(1, 11.0))))
    assert not consistent(extra(tokens(titleDocument=token(2, 9.0))))
    assert not consistent(extra(tokens(titleDocument=token(2, 11.0, replica="S"))))
    assert not consistent(extra(tokens(titleDocument=token(2.0, 11.0))))
    assert not consistent(extra(tokens(titleDocument=5)))


def test_malformed_token_maps_are_inconsistent():
    assert not consistent(extra(**{TOKEN_MAP: {"blob": "%%"}}))
    assert not consistent(extra(**{TOKEN_MAP: {"blob": blob(tokens())["blob"], "more": 1}}))
    assert not consistent(extra(**{TOKEN_MAP: None}))
    duplicate = base64.b64encode(b'{"map": {}, "map": {}}').decode()
    assert not consistent(extra(**{TOKEN_MAP: {"blob": duplicate}}))
    assert not consistent(extra(**{TOKEN_MAP: blob(tokens(), version=2)}))
    assert not consistent(extra({k: v for k, v in tokens().items() if k != "priority"}))


def test_without_the_derived_columns_only_equality_counts():
    assert derived_fields_consistent({"OTHER": 1}, {"OTHER": 1}, AFTER, BEFORE)
    assert derived_fields_consistent({}, {}, AFTER, BEFORE)
