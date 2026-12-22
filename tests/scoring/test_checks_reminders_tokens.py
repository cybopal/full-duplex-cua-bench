"""What one edit may change in a reminder's database row: token maps and the other columns."""
import json

import pytest

from duplexcua.scoring.checks.reminders_tokens import (decoded_token_map, row_preserved, token_map_advanced,
                                                       token_valid)
from tests.scoring.reminders_support import BANNER_COLUMN, REPLICA, TOKEN_COLUMN, blob, reminder, token, token_map

OTHER_REPLICA = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def test_token_shape():
    assert token_valid(token(0, -3.0)) and token_valid(token(2, 5, REPLICA.upper()))
    assert not token_valid(token(-1)) and not token_valid(token(True)) and not token_valid(token(1.0))
    assert not token_valid(token(time="x")) and not token_valid(token(time=float("inf")))
    assert not token_valid(token(replica=REPLICA.replace("-", ""))) and not token_valid(token(replica="nope"))
    assert not token_valid(token(replica=5)) and not token_valid(token(replica=REPLICA[:20].upper() + REPLICA[20:]))
    assert not token_valid({**token(), "more": 1}) and not token_valid(None)


def test_new_token_needs_a_positive_counter_and_a_time_that_is_not_negative():
    assert token_valid(token(1, 0.0), new=True)
    assert not token_valid(token(0), new=True) and not token_valid(token(1, -0.5), new=True)


def test_decoding_rejects_malformed_documents():
    assert decoded_token_map(token_map())["map"]["title"] == token()
    for value in ("x", {"blob": 5}, {"blob": "AAAA", "more": 1}, {"blob": "not base64 !"}, blob(b"not json"),
                  blob([1]), blob({"other": {}}), blob({"map": []}), blob(b'{"map": {}, "map": {}}'),
                  blob(b'{"map": {}, "x": NaN}'), blob(b'{"map": {}, "x": Infinity}')):
        with pytest.raises((KeyError, TypeError, ValueError)):
            decoded_token_map(value)


def test_equal_maps_are_accepted_without_decoding():
    assert token_map_advanced("opaque", "opaque", False) and token_map_advanced(None, None, True)
    assert not token_map_advanced("opaque", "other", False) and not token_map_advanced(None, token_map(), True)


def test_notes_edit_advances_the_notes_and_modification_tokens_only():
    before = token_map()
    assert token_map_advanced(before, token_map(notesDocument=token(2, 11.0), lastModifiedDate=token(3, 10.0)), False)
    assert not token_map_advanced(before, token_map(title=token(2)), False)
    assert not token_map_advanced(before, token_map(completed=token(2)), False)
    assert not token_map_advanced(before, token_map(completionDate=token()), False)


def test_completion_advances_its_tokens_and_may_add_the_completion_date():
    before = token_map()
    after = token_map(completed=token(2), lastModifiedDate=token(2, 12.0), completionDate=token(1, 0, OTHER_REPLICA))
    assert token_map_advanced(before, after, True)
    assert token_map_advanced(token_map(completionDate=token()), token_map(completionDate=token(4)), True)
    assert not token_map_advanced(before, token_map(notesDocument=token(2)), True)
    assert not token_map_advanced(before, token_map(completionDate=token(0)), True)
    assert not token_map_advanced(before, token_map(completionDate=token(1, -1.0)), True)
    assert not token_map_advanced(before, token_map(other=token()), True)


@pytest.mark.parametrize("after", [
    token(1, 11.0), token(0, 10.0), token(2, 9.0), token(2, 10.0, OTHER_REPLICA), token(2, 10.0, REPLICA.upper()),
    token(2.0), {**token(2), "more": 1}, None, token(2, 10 ** 400),
])
def test_an_advance_needs_a_higher_counter_no_earlier_time_and_the_same_replica(after):
    assert not token_map_advanced(token_map(), token_map(notesDocument=after), False)


def test_a_changed_token_must_have_been_well_formed_before():
    assert not token_map_advanced(token_map(notesDocument={"counter": 1}), token_map(notesDocument=token(2)), False)


def test_removed_tokens_and_a_changed_envelope_are_rejected():
    document = json.loads(json.dumps({"map": {"notesDocument": token(), "lastModifiedDate": token()}}))
    assert not token_map_advanced(token_map(), blob(document), False)
    assert not token_map_advanced(blob(document), blob({**document, "version": 2}), False)
    assert not token_map_advanced(blob({**document, "version": 1}), blob({**document, "version": 2}), False)
    assert not token_map_advanced(blob(document), blob(b"not json"), False)
    assert not token_map_advanced(blob(document), {"blob": 5}, False)


def row(**extra):
    return reminder("i1", "First", extra=extra)["extra"]


def test_unchanged_row_is_preserved():
    assert row_preserved(row(), row(), completing=False) and row_preserved(row(), row(), completing=True)


def test_columns_may_not_change_appear_or_disappear():
    assert not row_preserved(row(), row(ZFLAGGED=1), completing=False)
    assert not row_preserved(row(), row(ZFLAGGED=False), completing=False)
    assert not row_preserved(row(), row(ZNEW=None), completing=False)
    assert not row_preserved(row(ZNEW=None), row(), completing=True)


def test_token_map_column_follows_the_kind_of_edit():
    after = row(**{TOKEN_COLUMN: token_map(notesDocument=token(2))})
    assert row_preserved(row(), after, completing=False) and not row_preserved(row(), after, completing=True)


@pytest.mark.parametrize("before, after, kept", [
    (None, 5.0, True), (None, 0, True), (3.0, 3.5, True), (3, 3.0, True), (0, 2, True),
    (None, -1.0, False), (3.0, 2.0, False), (3.0, None, False), (-2.0, 1.0, False), ("x", 1.0, False),
    (None, "x", False), (None, True, False), (None, float("inf"), False),
])
def test_banner_date_may_only_move_forward(before, after, kept):
    assert row_preserved(row(**{BANNER_COLUMN: before}), row(**{BANNER_COLUMN: after}), completing=False) is kept


def test_completion_columns_must_record_the_completion_time():
    done = row(ZCOMPLETED=1, ZCOMPLETIONDATE=50.0)
    assert row_preserved(row(), done, completing=True, completed_at=50.0)
    assert not row_preserved(row(), done, completing=True, completed_at=50)
    assert not row_preserved(row(), row(ZCOMPLETED=True, ZCOMPLETIONDATE=50.0), completing=True, completed_at=50.0)
    assert not row_preserved(row(), row(ZCOMPLETED=0, ZCOMPLETIONDATE=50.0), completing=True, completed_at=50.0)
    assert not row_preserved(row(), done, completing=True)
    assert row_preserved(done, done, completing=True)


def test_a_number_too_large_to_compare_is_an_error():
    with pytest.raises(OverflowError):
        row_preserved(row(), row(**{BANNER_COLUMN: 10 ** 400}), completing=False)
