"""Identities of the records of a Contacts database."""
import pytest

from duplexcua.scoring.checks.contacts_records import records_by_identity

INFO, RECORD, NOTE, CONTAINER, CONFIG = 1, 2, 3, 4, 5


def tables():
    return {
        "Z_PRIMARYKEY": [{"Z_ENT": INFO, "Z_NAME": "ABCDInfo"}, {"Z_ENT": RECORD, "Z_NAME": "ABCDRecord"},
                         {"Z_ENT": NOTE, "Z_NAME": "ABCDNote"}, {"Z_ENT": CONTAINER, "Z_NAME": "CNCDContainer"},
                         {"Z_ENT": CONFIG, "Z_NAME": "ABCDDistributionListConfig"}],
        "ZABCDRECORD": [
            {"Z_PK": 90, "Z_ENT": INFO, "ZCONTAINER2": 91},
            {"Z_PK": 91, "Z_ENT": CONTAINER, "ZUNIQUEID": "c:ABContainer", "ZTYPE": 0, "ZISALL": 1,
             "ZREMOTELOCATION": "local", "ZINFO": 90},
            {"Z_PK": 1, "Z_ENT": RECORD, "ZUNIQUEID": "u1", "ZFIRSTNAME": "Pat"},
            {"Z_PK": 2, "Z_ENT": RECORD, "ZUNIQUEID": "u2", "ZNAME": "Team"},
            {"Z_PK": 50, "Z_ENT": NOTE, "ZCONTACT": 1},
            {"Z_PK": 60, "Z_ENT": CONFIG},
            {"Z_PK": 3, "Z_ENT": None, "ZUNIQUEID": "u3"},
        ]}


def identities(source_tables):
    return records_by_identity({"tables": {"main": source_tables}})


def test_each_record_has_one_identity():
    found = identities(tables())
    assert set(found) == {("main", "ABCDInfo", 90), ("main", "auxiliary:CNCDContainer", 91), ("main", "contact", "u1"),
                          ("main", "contact", "u2"), ("main", "auxiliary:ABCDNote", 50),
                          ("main", "auxiliary:ABCDDistributionListConfig", 60), ("main", "contact", "u3")}
    assert found[("main", "contact", "u2")]["ZNAME"] == "Team"


def test_sources_are_kept_apart():
    found = records_by_identity({"tables": {"a": tables(), "b": tables()}})
    assert len(found) == 14 and ("b", "contact", "u1") in found


@pytest.mark.parametrize("edit", [
    lambda t: t["ZABCDRECORD"].append({"Z_PK": 9, "Z_ENT": RECORD, "ZUNIQUEID": None}),       # no unique id
    lambda t: t["ZABCDRECORD"].append({"Z_PK": 9, "Z_ENT": RECORD, "ZUNIQUEID": "u1"}),       # repeated identity
    lambda t: t["Z_PRIMARYKEY"].append({"Z_ENT": RECORD, "Z_NAME": "Again"}),                 # ambiguous entity
    lambda t: t["ZABCDRECORD"][0].update(ZNOTE="x"),                                          # metadata with content
    lambda t: t["ZABCDRECORD"][0].update(Z_PK=None),
    lambda t: t["ZABCDRECORD"][4].update(Z_PK=0),                                             # auxiliary without key
    lambda t: t["ZABCDRECORD"][4].update(ZNAME="x"),
    lambda t: t["ZABCDRECORD"][1].update(ZTYPE=1),                                            # not the local container
    lambda t: t["ZABCDRECORD"][1].update(ZUNIQUEID="c:Other"),
    lambda t: t["ZABCDRECORD"][1].pop("ZINFO"),
    lambda t: t["ZABCDRECORD"][1].update(ZNICKNAME="x"),
    lambda t: t["ZABCDRECORD"][0].update(ZCONTAINER2=5),                                      # container without metadata
])
def test_rows_that_fit_no_kind_raise(edit):
    source_tables = tables()
    edit(source_tables)
    with pytest.raises(ValueError):
        identities(source_tables)


def test_missing_record_table_is_an_error():
    with pytest.raises(KeyError):
        identities({"Z_PRIMARYKEY": []})
