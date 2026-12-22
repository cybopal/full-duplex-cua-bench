"""The Contacts database audit on a synthetic store."""
import copy

import pytest

from duplexcua.scoring.checks.contacts_database import database_preserved, display_name
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
SOURCE = "main.abcddb"
INFO, RECORD, NOTE, CONTAINER = 1, 2, 3, 4


def record(pk, uid, first=None, last=None, name=None, **extra):
    return {"Z_PK": pk, "Z_ENT": RECORD, "Z_OPT": 1, "ZUNIQUEID": uid, "ZFIRSTNAME": first, "ZLASTNAME": last,
            "ZNAME": name, "ZORGANIZATION": None, "ZNOTE": None, "ZMODIFICATIONDATE": 100.0,
            "ZMODIFICATIONDATEYEARLESS": 10.0, "ZSTRINGFORINDEXING": "idx", "ZNAMENORMALIZED": name, **extra}


def database():
    tables = {
        "Z_PRIMARYKEY": [{"Z_ENT": INFO, "Z_NAME": "ABCDInfo", "Z_MAX": 1}, {"Z_ENT": RECORD, "Z_NAME": "ABCDRecord", "Z_MAX": 4},
                         {"Z_ENT": NOTE, "Z_NAME": "ABCDNote", "Z_MAX": 1}, {"Z_ENT": CONTAINER, "Z_NAME": "CNCDContainer", "Z_MAX": 1}],
        "ZABCDRECORD": [
            {"Z_PK": 90, "Z_ENT": INFO, "Z_OPT": 1, "ZCONTAINER2": 91, "ZMODIFICATIONDATE": 100.0, "ZMODIFICATIONDATEYEARLESS": 10.0},
            {"Z_PK": 91, "Z_ENT": CONTAINER, "Z_OPT": 1, "ZUNIQUEID": "c:ABContainer", "ZTYPE": 0, "ZISALL": 1,
             "ZREMOTELOCATION": "local", "ZINFO": 90},
            record(1, "u1", "Pat", "Doe", ZNOTE="old note"),
            record(2, "u2", "Lee", "Roe"),
            record(3, "u3", name="Team"),
            {"Z_PK": 50, "Z_ENT": NOTE, "Z_OPT": 1, "ZCONTACT": 1, "ZNOTE": "old note"},
        ],
        "Z_22PARENTGROUPS": [{"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 1}],
        "ZABCDNOTE": [{"Z_PK": 1, "Z_OPT": 1, "ZCONTACT": 1, "ZTEXT": "old note"}],
        "ZABCDEMAILADDRESS": [{"Z_PK": 1, "Z_OPT": 1, "ZOWNER": 1, "ZADDRESS": "old@x", "ZADDRESSNORMALIZED": "old@x",
                               "ZORDERINGINDEX": 3, "ZIOSLEGACYIDENTIFIER": 7, "ZLABEL": "work"}],
        "ZABCDCONTACTINDEX": [{"Z_PK": 1, "Z_OPT": 1, "ZCONTACT": 1, "ZSTRINGFORINDEXING": "pat doe"}],
        "ACHANGE": [{"Z_PK": 1, "ZX": "a"}], "ATRANSACTION": [{"Z_PK": 1, "ZX": "t"}], "ATRANSACTIONSTRING": [{"Z_PK": 1}],
    }
    return {"consistent": True, "export_sources": [SOURCE], "tables": {SOURCE: tables, "other.abcddb": {"ZABCDRECORD": [{"junk": 1}]}}}


def rows(db, table):
    return db["tables"][SOURCE][table]


def audit(after, changes=(), before=None, tiers=None, name_format="given_first"):
    params = {"changes": list(changes), "text_tiers": tiers or {}, "name_format": name_format}
    return database_preserved(before or database(), after, params)


NOTE_CHANGE = {"collection": "items", "key": "name", "value": "Pat Doe", "card_changes": {"NOTE": "old note\nnew line"}}
EMAIL_CHANGE = {"collection": "items", "key": "name", "value": "Pat Doe", "card_changes": {"EMAIL": "new@x"}}
ORG_CHANGE = {"collection": "items", "key": "name", "value": "Pat Doe", "card_changes": {"ORG": "Works;"}}
RENAME = {"collection": "groups", "key": "name", "value": "Team", "set": {"name": "Crew"}}
MEMBERS = {"collection": "groups", "key": "name", "value": "Team", "set": {"members": ["Pat Doe", "Lee Roe"]}}
NEW_LIST = {"collection": "groups", "add": {"name": "Fresh", "members": ["Lee Roe"]}}


def test_display_name_formats():
    assert display_name("Doe", "Pat", "given_first") == "Pat Doe" and display_name("", "Pat", "given_first") == "Pat"
    assert display_name("Doe", "Pat", "family_first") == "DoePat"


def test_untouched_database_is_preserved_and_bookkeeping_may_differ():
    after = database()
    assert audit(after)
    rows(after, "ZABCDRECORD")[2].update(Z_OPT=5, ZMODIFICATIONDATE=200.0)
    rows(after, "ZABCDRECORD")[0].update(Z_OPT=9)
    assert audit(after)


@pytest.mark.parametrize("edit", [
    lambda db: db.update(consistent=False),
    lambda db: db["tables"].pop("other.abcddb"),
    lambda db: db.update(export_sources=[]),
    lambda db: db["tables"]["other.abcddb"]["ZABCDRECORD"].append({"junk": 2}),
    lambda db: rows(db, "ZABCDRECORD").pop(3),
    lambda db: rows(db, "ZABCDRECORD")[3].update(ZFIRSTNAME="Leo"),
    lambda db: rows(db, "ZABCDRECORD")[2].update(ZMODIFICATIONDATEYEARLESS=11.0),
    lambda db: rows(db, "ZABCDRECORD")[2].update(ZSTRINGFORINDEXING="other"),
    lambda db: rows(db, "ZABCDRECORD")[0].update(ZMODIFICATIONDATE=200.0),
    lambda db: rows(db, "ZABCDRECORD")[1].update(Z_OPT=2),
    lambda db: rows(db, "ZABCDRECORD")[5].update(ZNOTE="edited"),
    lambda db: rows(db, "ZABCDRECORD").append(record(7, "u7", name="Uninvited")),
    lambda db: rows(db, "ACHANGE").append({"Z_PK": 2}),
    lambda db: rows(db, "Z_PRIMARYKEY")[1].update(Z_MAX=5),
    lambda db: rows(db, "Z_22PARENTGROUPS").append({"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 2}),
    lambda db: rows(db, "ZABCDNOTE")[0].update(ZTEXT="edited"),
    lambda db: rows(db, "ZABCDEMAILADDRESS")[0].update(ZADDRESS="new@x"),
    lambda db: rows(db, "ZABCDCONTACTINDEX")[0].update(ZSTRINGFORINDEXING="x"),
    lambda db: rows(db, "ATRANSACTIONSTRING").append({"Z_PK": 2}),
    lambda db: db["tables"][SOURCE].update(ZNEW=[]),
    lambda db: db["tables"][SOURCE].update(ACHANGE=None),
])
def test_unrequested_differences_fail(edit):
    after = database()
    edit(after)
    assert not audit(after)


def note_edit(text="old note\nnew line"):
    after = database()
    rows(after, "ZABCDRECORD")[2].update(ZNOTE=text, ZSTRINGFORINDEXING="new idx", Z_OPT=2, ZMODIFICATIONDATEYEARLESS=11.0,
                                         ZMODIFICATIONDATE=200.0)
    rows(after, "ZABCDRECORD")[5].update(ZNOTE=text, Z_OPT=2)
    rows(after, "ZABCDNOTE")[0].update(ZTEXT=text, Z_OPT=2)
    rows(after, "ZABCDCONTACTINDEX")[0].update(ZSTRINGFORINDEXING="pat doe new line", Z_OPT=2)
    rows(after, "ACHANGE").append({"Z_PK": 2, "ZX": "b"})
    rows(after, "Z_PRIMARYKEY")[1].update(Z_MAX=5)
    return after


def test_requested_note_edit_and_its_side_effects():
    assert audit(note_edit(), [NOTE_CHANGE])
    assert not audit(note_edit("old note\nother line"), [NOTE_CHANGE])
    assert not audit(note_edit("Old note\nnew line"), [NOTE_CHANGE])
    assert audit(note_edit("old note\nNew line"), [NOTE_CHANGE], tiers={"new line": {"tier": "text"}})
    assert not audit(note_edit(), [{**NOTE_CHANGE, "value": "Lee Roe"}])
    assert not audit(note_edit(), [NOTE_CHANGE], name_format="family_first")


def test_note_edit_side_effects_are_bounded():
    for edit in (lambda db: rows(db, "ACHANGE")[0].update(ZX="rewritten"),
                 lambda db: rows(db, "ACHANGE")[1].update(Z_PK=0),
                 lambda db: rows(db, "Z_PRIMARYKEY")[1].update(Z_MAX=3),
                 lambda db: rows(db, "Z_PRIMARYKEY")[0].update(Z_MAX=2),
                 lambda db: rows(db, "ZABCDNOTE")[0].update(Z_OPT=0),
                 lambda db: rows(db, "ZABCDNOTE")[0].update(ZCONTACT=2),
                 lambda db: rows(db, "ZABCDRECORD")[5].update(Z_OPT=0),
                 lambda db: rows(db, "ZABCDRECORD")[5].update(ZCONTACT=2)):
        after = note_edit()
        edit(after)
        assert not audit(after, [NOTE_CHANGE])
    namesake = database()
    rows(namesake, "ZABCDRECORD").append(record(8, "u8", "Pat", "Doe"))
    after = copy.deepcopy(namesake)
    rows(after, "ZABCDRECORD")[5].update(ZNOTE="old note\nnew line")
    assert not audit(after, [NOTE_CHANGE], before=namesake)


def test_requested_email_and_organisation_edits():
    after = database()
    rows(after, "ZABCDEMAILADDRESS")[0].update(ZADDRESS="new@x", ZADDRESSNORMALIZED="new@x", ZORDERINGINDEX=0,
                                                ZIOSLEGACYIDENTIFIER=-1, Z_OPT=2)
    assert audit(after, [EMAIL_CHANGE]) and not audit(after, [])
    for edit in ({"ZADDRESSNORMALIZED": "other@x"}, {"ZORDERINGINDEX": 5}, {"ZLABEL": "home"}, {"ZIOSLEGACYIDENTIFIER": -1.0}):
        wrong = copy.deepcopy(after)
        rows(wrong, "ZABCDEMAILADDRESS")[0].update(edit)
        assert not audit(wrong, [EMAIL_CHANGE])
    after = database()
    rows(after, "ZABCDRECORD")[2].update(ZORGANIZATION="Works", ZSTRINGFORINDEXING="works")
    assert audit(after, [ORG_CHANGE]) and not audit(after, [])
    with pytest.raises(KeyError):
        audit(database(), [{**ORG_CHANGE, "card_changes": {"TEL": "1"}}])


def test_list_rename_and_normalised_name():
    after = database()
    rows(after, "ZABCDRECORD")[4].update(ZNAME="Crew", ZMODIFICATIONDATEYEARLESS=11.0, ZMODIFICATIONDATE=200.0)
    rows(after, "ZABCDRECORD")[0].update(ZMODIFICATIONDATE=200.0, ZMODIFICATIONDATEYEARLESS=11.0)
    assert audit(after, [RENAME]) and not audit(after, [])
    rows(after, "ZABCDRECORD")[4].update(ZNAMENORMALIZED="crew")
    assert not audit(after, [RENAME]) and audit(after, [RENAME], tiers={"Crew": {"tier": "name"}})


def test_membership_changes_only_for_named_lists_and_known_people():
    after = database()
    rows(after, "Z_22PARENTGROUPS").append({"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 2})
    rows(after, "ZABCDRECORD")[3].update(ZMODIFICATIONDATE=200.0, ZMODIFICATIONDATEYEARLESS=11.0)
    assert audit(after, [MEMBERS]) and not audit(after, [RENAME])
    for extra in ({"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 2}, {"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 77},
                  {"Z_19PARENTGROUPS1": 3, "Z_22CONTACTS": 2, "ZX": 1}, {"Z_19PARENTGROUPS1": 8, "Z_22CONTACTS": 2}):
        wrong = copy.deepcopy(after)
        rows(wrong, "Z_22PARENTGROUPS").append(extra)
        assert not audit(wrong, [MEMBERS])
    # A contact whose membership did not change keeps its yearless date.
    rows(after, "ZABCDRECORD")[2].update(ZMODIFICATIONDATE=200.0, ZMODIFICATIONDATEYEARLESS=11.0)
    assert not audit(after, [MEMBERS])


def test_new_list_is_counted_and_found_by_name_tier():
    after = database()
    rows(after, "ZABCDRECORD").append(record(4, "u4", name="fresh"))
    rows(after, "ZABCDRECORD")[1].update(Z_OPT=2)
    assert audit(after, [NEW_LIST]) and not audit(after, [])
    rows(after, "Z_22PARENTGROUPS").append({"Z_19PARENTGROUPS1": 4, "Z_22CONTACTS": 2})
    assert not audit(after, [NEW_LIST]) and audit(after, [NEW_LIST], tiers={"Fresh": {"tier": "name"}})
    rows(after, "ZABCDRECORD").append(record(5, "u5", name="second"))
    assert not audit(after, [NEW_LIST], tiers={"Fresh": {"tier": "name"}})


def run(state, on_error=None, **params):
    entry = {"fn": "contacts.database_preserved",
             "params": {"section": "app", "changes": [], "text_tiers": {}, "name_format": "given_first", **params}}
    if on_error:
        entry["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("contacts", state, [entry], "")["checks"]]


def test_registered_check_yields_one_check_and_lets_errors_through():
    state = {"app": {"db": database()}, "initial": {"app": {"db": database()}}}
    assert run(state) == [("original_uids_and_db_fields", True)]
    rows(state["app"]["db"], "ZABCDRECORD")[3].update(ZFIRSTNAME="Leo")
    assert run(state) == [("original_uids_and_db_fields", False)]
    with pytest.raises(KeyError):
        run({"app": {}, "initial": {"app": {"db": database()}}})
    broken = {"app": {"db": database()}, "initial": {"app": {"db": database()}}}
    rows(broken["app"]["db"], "ZABCDRECORD")[2].update(ZUNIQUEID=None)
    with pytest.raises(ValueError):
        run(broken)
    assert run(broken, on_error="required_evidence") == [("required_evidence", False)]
