"""Audit of the Contacts database: a trial changed nothing but what its task asked for.

The collected section holds ``db``: ``{"consistent", "tables": {source: {table: [row]}}, "export_sources"?}``,
a snapshot of every address book source. The audit compares the snapshot taken before the trial with the
final one. Everything is preserved verbatim unless a rule below allows a difference, and every allowance is
derived from the task's ``changes`` (see ``record_changes``) and the *initial* database, never from what the
final state shows:

* records (``ZABCDRECORD``) are identified by source and unique id (system and auxiliary rows by their entity
  and primary key). No record may disappear; the number of new records equals the number of lists the
  changes add. Bookkeeping columns may always differ; a record a change edits may differ in the columns that
  change stands for and in its search index;
* a contact's note row may differ only for the one contact whose note a change rewrites, and only to the
  requested text;
* the other tables of a source the trial exported must be equal as multisets of rows, except: the persistent
  history may grow, primary key counters may advance, list memberships may change for the lists a change
  names, and the note, e-mail and search index rows of an edited contact may take the requested values;
* sources the trial did not export must be equal table by table.

The schema names are those of the Contacts store; none of this module depends on a task.

Condition registered here (for ``evidence.conditions``):

``database_consistent``   the snapshot was taken from a database at rest
"""
from __future__ import annotations

import math
from typing import Any, Iterator, Mapping, Sequence

from .contacts_records import (AUXILIARY, CONTACT, CONTAINER_ENTITY, ENTITY_TABLE, NOTE_ENTITY, RECORDS_TABLE,
                               SYSTEM_ENTITY, RecordKey, records_by_identity)
from .declared_tiers import DeclaredTiers
from .evidence import condition
from .record_changes import GROUPS, bag
from .registry import Check, check, register
from .sections import Collected, collected, initial_state

CHECK = "original_uids_and_db_fields"
CONTACTS = "items"
GIVEN_FIRST, FAMILY_FIRST = "given_first", "family_first"

MEMBERSHIP_TABLE = "Z_22PARENTGROUPS"
MEMBERSHIP_GROUP, MEMBERSHIP_CONTACT = "Z_19PARENTGROUPS1", "Z_22CONTACTS"
HISTORY_TABLES = ("ACHANGE", "ATRANSACTION")
NOTE_TABLE, EMAIL_TABLE, INDEX_TABLE = "ZABCDNOTE", "ZABCDEMAILADDRESS", "ZABCDCONTACTINDEX"
OWNED_ROW_TABLES = (NOTE_TABLE, EMAIL_TABLE, INDEX_TABLE)
# Entities whose primary key counter advances when a record is edited.
COUNTED_ENTITIES = frozenset({"CHANGE", "TRANSACTION", "TRANSACTIONSTRING", "ABCDRecord"})
# Columns the store rewrites on its own whenever it saves a record.
BOOKKEEPING_COLUMNS = frozenset({"Z_OPT", "ZMODIFICATIONDATE", "ZCREATIONDATE", "ZVERSION",
                                 "ZMODIFICATIONEXTERNALDATETIME", "ZEXTERNALMODIFICATIONTAG"})
# Record column behind each card property a change may replace (none: the value lives in another table).
CARD_PROPERTY_COLUMNS = {"NOTE": "ZNOTE", "ORG": "ZORGANIZATION", "EMAIL": None}
# Values the store resets on an e-mail row when its address is edited.
EMAIL_RESET_VALUES = (("ZORDERINGINDEX", 0), ("ZIOSLEGACYIDENTIFIER", -1))
EMAIL_COLUMNS = frozenset({"ZADDRESS", "ZADDRESSNORMALIZED", "ZORDERINGINDEX", "ZIOSLEGACYIDENTIFIER", "Z_OPT"})


def display_name(last: Any, first: Any, name_format: str) -> Any:
    """A contact's name as the task writes it: given name first with a space, or family name first."""
    if name_format == GIVEN_FIRST:
        return " ".join(part for part in (first, last) if part)
    return last + first


def _is_counter(row: Mapping[str, Any], column: str) -> bool:
    return type(row.get(column)) is int and row[column] >= 0


def _advanced(before: Mapping[str, Any], after: Mapping[str, Any], column: str) -> bool:
    return _is_counter(before, column) and _is_counter(after, column) and after[column] >= before[column]


def _without(row: Mapping[str, Any], columns: Any) -> dict[str, Any]:
    return {column: value for column, value in row.items() if column not in columns}


def _by_integer(rows: Sequence[Mapping[str, Any]], column: str) -> dict[int, Mapping[str, Any]] | None:
    """Rows by an integer column; nothing when a value is missing, not an integer or repeated."""
    result: dict[int, Mapping[str, Any]] = {}
    for row in rows:
        value = row.get(column)
        if type(value) is not int or value in result:
            return None
        result[value] = row
    return result


def _refreshed_dates(before: Mapping[str, Any], after: Mapping[str, Any]) -> set[str]:
    """The modification date columns that may differ: only finite numbers on both sides, and the yearless
    date only together with the date it is derived from."""
    def numeric(column: str) -> bool:
        return all(type(row.get(column)) in (int, float) and -math.inf < row[column] < math.inf
                   for row in (before, after))
    if not (numeric("ZMODIFICATIONDATE") and numeric("ZMODIFICATIONDATEYEARLESS")):
        return set()
    if before["ZMODIFICATIONDATE"] != after["ZMODIFICATIONDATE"]:
        return {"ZMODIFICATIONDATE", "ZMODIFICATIONDATEYEARLESS"}
    return {"ZMODIFICATIONDATE"}


def _is_person(row: Mapping[str, Any]) -> bool:
    return bool(row.get("ZFIRSTNAME") or row.get("ZLASTNAME"))


def _is_list(row: Mapping[str, Any]) -> bool:
    return bool(row.get("ZNAME")) and not row.get("ZFIRSTNAME") and not row.get("ZLASTNAME")


class _Audit:
    """The two snapshots (restricted to the exported sources) and what the changes allow."""

    def __init__(self, before_db: Mapping[str, Any], after_db: Mapping[str, Any],
                 changes: Sequence[Mapping[str, Any]], tiers: DeclaredTiers, name_format: str) -> None:
        self.before_db, self.after_db = before_db, after_db
        self.changes, self.tiers, self.name_format = changes, tiers, name_format
        self.before = records_by_identity(before_db)
        self.after = records_by_identity(after_db)
        # Label of an edited record -> the record columns its change stands for.
        self.edited_columns: dict[Any, set] = {}
        # Contact name -> requested note text.
        self.requested_notes: dict[Any, Any] = {}
        # Renamed list -> requested name.
        self.renamed: dict[RecordKey, Any] = {}
        self._read_edits()
        self._read_renames()
        self.people = {key: row for key, row in self.before.items() if key[1] == CONTACT and _is_person(row)}
        self.lists = {key: row for key, row in self.before.items() if key[1] == CONTACT and _is_list(row)}
        # Records whose modification date a change refreshes.
        self.touched: set = set()
        self.lists_changed = self.lists_added = False
        self._read_touched()

    def name_of(self, row: Mapping[str, Any]) -> Any:
        return display_name(row.get("ZLASTNAME") or "", row.get("ZFIRSTNAME") or "", self.name_format)

    def person(self, name: Any) -> RecordKey | None:
        """The one initial contact with this name, if there is exactly one."""
        hits = [key for key, row in self.people.items() if self.name_of(row) == name]
        return hits[0] if len(hits) == 1 else None

    def _read_edits(self) -> None:
        for change in self.changes:
            if change["collection"] == CONTACTS and "card_changes" in change:
                self.edited_columns[change["value"]] = {CARD_PROPERTY_COLUMNS[name] for name in change["card_changes"]}
                if change.get("key") == "name" and "NOTE" in change["card_changes"]:
                    self.requested_notes[change["value"]] = change["card_changes"]["NOTE"]
            elif change["collection"] == GROUPS and change.get("set"):
                self.edited_columns[change["value"]] = {"ZNAME"}

    def _read_renames(self) -> None:
        for change in self.changes:
            if change["collection"] == GROUPS and change.get("key") == "name" and "name" in change.get("set", {}):
                hits = [key for key, row in self.before.items()
                        if key[1] == CONTACT and row.get("ZNAME") == change["value"]
                        and not row.get("ZFIRSTNAME") and not row.get("ZLASTNAME")]
                if len(hits) == 1:
                    self.renamed[hits[0]] = change["set"]["name"]

    def _read_touched(self) -> None:
        for change in self.changes:
            if change["collection"] == CONTACTS and change.get("key") == "name" and change.get("card_changes"):
                key = self.person(change["value"])
                if key is not None:
                    self.touched.add(key)
            if change["collection"] != GROUPS:
                continue
            added, fields = "add" in change, change.get("set", {})
            self.lists_added = self.lists_added or added
            self.lists_changed = self.lists_changed or added or bool({"name", "members"} & fields.keys())
            if added:
                for name in change["add"].get("members", []):
                    key = self.person(name)
                    if key is not None:
                        self.touched.add(key)
                continue
            if change.get("key") != "name" or not ({"name", "members"} & fields.keys()):
                continue
            hits = [key for key, row in self.lists.items() if row["ZNAME"] == change["value"]]
            if len(hits) != 1:
                continue
            key = hits[0]
            self.touched.add(key)
            if "members" in fields:
                self._touch_changed_members(key, fields["members"])

    def _touch_changed_members(self, list_key: RecordKey, wanted_names: Sequence[Any]) -> None:
        """Contacts that join or leave a list are touched, provided the initial memberships are unambiguous."""
        relations = self.before_db["tables"][list_key[0]].get(MEMBERSHIP_TABLE)
        if not isinstance(relations, list):
            return
        member_keys = [relation.get(MEMBERSHIP_CONTACT) for relation in relations
                       if relation.get(MEMBERSHIP_GROUP) == self.lists[list_key]["Z_PK"]]
        previous = [key for primary_key in member_keys for key, row in self.people.items()
                    if key[0] == list_key[0] and row["Z_PK"] == primary_key]
        wanted = [self.person(name) for name in wanted_names]
        if (len(previous) != len(member_keys) or len(set(previous)) != len(previous)
                or any(key is None or key[0] != list_key[0] for key in wanted)):
            return
        self.touched.update(set(previous) ^ set(wanted))

    # ------------------------------------------------------------------------------------------ records

    def records_preserved(self) -> bool:
        for key, row in self.before.items():
            if key not in self.after:
                return False
            final = self.after[key]
            if key[1] == AUXILIARY + NOTE_ENTITY:
                if not self._note_record_preserved(key, row, final):
                    return False
            elif key[1] == AUXILIARY + CONTAINER_ENTITY and self.lists_added:
                if not (_is_counter(row, "Z_OPT") and _is_counter(final, "Z_OPT")) or final["Z_OPT"] < row["Z_OPT"]:
                    return False
                if _without(row, {"Z_OPT"}) != _without(final, {"Z_OPT"}):
                    return False
            elif key[1].startswith(AUXILIARY):
                if row != final:
                    return False
            elif key[1] == SYSTEM_ENTITY:
                if not self._system_record_preserved(row, final):
                    return False
            elif not self._contact_record_preserved(key, row, final):
                return False
        return True

    def _system_record_preserved(self, row: Mapping[str, Any], final: Mapping[str, Any]) -> bool:
        left, right = dict(row), dict(final)
        if _is_counter(left, "Z_OPT") and _is_counter(right, "Z_OPT"):
            left.pop("Z_OPT")
            right.pop("Z_OPT")
        if self.lists_changed:
            for column in _refreshed_dates(left, right):
                left.pop(column)
                right.pop(column)
        return left == right

    def _contact_record_preserved(self, key: RecordKey, row: Mapping[str, Any], final: Mapping[str, Any]) -> bool:
        label = self.name_of(row) or row.get("ZNAME")
        omit = BOOKKEEPING_COLUMNS | self.edited_columns.get(label, set())
        if key in self.touched:
            omit = omit | (_refreshed_dates(row, final) & {"ZMODIFICATIONDATEYEARLESS"})
        if (key in self.renamed and self.tiers.is_name(self.renamed[key])
                and self.tiers.name_equal(self.renamed[key], final.get("ZNAME"))
                and row.get("ZNAME") != final.get("ZNAME")):
            omit = omit | {"ZNAMENORMALIZED"}
        if label in self.edited_columns:
            omit = omit | {"ZSTRINGFORINDEXING"}
        return _without(row, omit) == _without(final, omit)

    def _note_record_preserved(self, key: RecordKey, row: Mapping[str, Any], final: Mapping[str, Any]) -> bool:
        """A note row may change only with its one owner, to the text a change requests for that contact."""
        owner = row.get("ZCONTACT")
        owners = [(k, r) for k, r in self.before.items()
                  if k[0] == key[0] and k[1] == CONTACT and type(owner) is int and type(r.get("Z_PK")) is int
                  and r["Z_PK"] == owner]
        if len(owners) != 1:
            return row == final
        owner_key, original = owners[0]
        label = self.name_of(original)
        if label not in self.requested_notes:
            return row == final
        namesakes = [r for k, r in self.before.items() if k[1] == CONTACT and self.name_of(r) == label]
        if len(namesakes) != 1:
            return False
        final_owner = self.after.get(owner_key, {})
        expected = self.requested_notes[label]
        if (type(expected) is not str or type(original.get("ZNOTE")) is not str
                or row.get("ZNOTE") != original["ZNOTE"] or final_owner.get("Z_PK") != owner
                or not self.tiers.lines_equal(final_owner.get("ZNOTE"), expected, original["ZNOTE"])
                or not self.tiers.lines_equal(final.get("ZNOTE"), expected, original["ZNOTE"])):
            return False
        left, right = dict(row), dict(final)
        left.pop("ZNOTE")
        right.pop("ZNOTE")
        if "Z_OPT" in left or "Z_OPT" in right:
            if not (_is_counter(left, "Z_OPT") and _is_counter(right, "Z_OPT")) or right["Z_OPT"] < left["Z_OPT"]:
                return False
            left.pop("Z_OPT")
            right.pop("Z_OPT")
        return left == right

    # ------------------------------------------------------------------------------------- other tables

    def tables_preserved(self) -> bool:
        edits: dict[RecordKey, dict] = {}
        for change in self.changes:
            if change["collection"] == CONTACTS and change.get("key") == "name":
                key = self.person(change["value"])
                if key is not None:
                    edits.setdefault(key, {}).update(change.get("card_changes", {}))
        membership_lists = self._membership_lists()
        for source, tables in self.before_db["tables"].items():
            current = self.after_db["tables"].get(source, {})
            if set(tables) != set(current):
                return False
            active = any(key[0] == source for key in self.touched | membership_lists)
            for table, left in tables.items():
                right = current[table]
                if not isinstance(left, list) or not isinstance(right, list):
                    return False
                if table == RECORDS_TABLE or bag(left) == bag(right):
                    continue
                if table in HISTORY_TABLES and active:
                    allowed = _history_grew(left, right)
                elif table == ENTITY_TABLE and active:
                    allowed = _counters_advanced(left, right)
                elif table == MEMBERSHIP_TABLE:
                    allowed = self._memberships_preserved(source, left, right, membership_lists)
                elif table in OWNED_ROW_TABLES:
                    allowed = self._owned_rows_preserved(source, table, left, right, edits)
                else:
                    allowed = False
                if not allowed:
                    return False
        return True

    def _membership_lists(self) -> set:
        """The lists whose memberships a change sets: lists it adds (found by name among the new records) and
        initial lists whose members it replaces."""
        found = set()
        for change in self.changes:
            if change["collection"] != GROUPS:
                continue
            if "add" in change:
                hits = [key for key, row in self.after.items()
                        if key not in self.before and key[1] == CONTACT
                        and self.tiers.is_name(change["add"].get("name"))
                        and self.tiers.name_equal(change["add"].get("name"), row.get("ZNAME"))
                        and not row.get("ZFIRSTNAME") and not row.get("ZLASTNAME")]
            elif change.get("key") == "name" and "members" in change.get("set", {}):
                hits = [key for key, row in self.lists.items() if row["ZNAME"] == change["value"]]
            else:
                continue
            if len(hits) == 1:
                found.add(hits[0])
        return found

    def _owner(self, source: Any, row: Mapping[str, Any], column: str) -> RecordKey | None:
        """The one contact of ``source`` that a row points to and that kept its primary key."""
        primary_key = row.get(column)
        hits = [key for key, person in self.people.items()
                if key[0] == source and type(primary_key) is int and person.get("Z_PK") == primary_key
                and self.after.get(key, {}).get("Z_PK") == primary_key]
        return hits[0] if len(hits) == 1 else None

    def _memberships_preserved(self, source: Any, left: Sequence[Any], right: Sequence[Any], lists: set) -> bool:
        primary_keys = {self.after[key]["Z_PK"] for key in lists if key[0] == source}
        if not primary_keys:
            return False

        def changeable(row: Mapping[str, Any]) -> bool:
            return (set(row) == {MEMBERSHIP_GROUP, MEMBERSHIP_CONTACT} and type(row.get(MEMBERSHIP_GROUP)) is int
                    and row[MEMBERSHIP_GROUP] in primary_keys
                    and self._owner(source, row, MEMBERSHIP_CONTACT) is not None)
        if bag(row for row in left if not changeable(row)) != bag(row for row in right if not changeable(row)):
            return False
        # A repeated membership row is not a second membership.
        return all(count == 1 for rows in (left, right)
                   for count in bag(row for row in rows if changeable(row)).values())

    def _owned_rows_preserved(self, source: Any, table: str, left: Sequence[Any], right: Sequence[Any],
                              edits: Mapping[RecordKey, Mapping[str, Any]]) -> bool:
        earlier, later = _by_integer(left, "Z_PK"), _by_integer(right, "Z_PK")
        if earlier is None or later is None or earlier.keys() != later.keys():
            return False
        for primary_key, row in earlier.items():
            final = later[primary_key]
            if bag([row]) == bag([final]):
                continue
            if set(row) != set(final):
                return False
            owner = self._owner(source, row, "ZOWNER" if table == EMAIL_TABLE else "ZCONTACT")
            if owner is None or not _advanced(row, final, "Z_OPT"):
                return False
            if table == INDEX_TABLE:
                if owner not in self.touched:
                    return False
                if not all(type(r.get("ZSTRINGFORINDEXING")) is str for r in (row, final)):
                    return False
                omit: Any = {"ZSTRINGFORINDEXING", "Z_OPT"}
            elif table == NOTE_TABLE:
                expected = edits.get(owner, {}).get("NOTE")
                if type(expected) is not str:
                    return False
                if not self.tiers.lines_equal(final.get("ZTEXT"), expected, row.get("ZTEXT", "")):
                    return False
                omit = {"ZTEXT", "Z_OPT"}
            else:
                expected = edits.get(owner, {}).get("EMAIL")
                if type(expected) is not str or final.get("ZADDRESS") != expected:
                    return False
                if final.get("ZADDRESSNORMALIZED") != expected:
                    return False
                for column, reset in EMAIL_RESET_VALUES:
                    unchanged = row[column] == final[column] and type(row[column]) is type(final[column])
                    if not unchanged and (type(final[column]) is not int or final[column] != reset):
                        return False
                omit = EMAIL_COLUMNS
            if bag([_without(row, omit)]) != bag([_without(final, omit)]):
                return False
        return True


def _history_grew(left: Sequence[Any], right: Sequence[Any]) -> bool:
    """The persistent history only grew: every earlier row is still there, added rows have higher keys."""
    earlier, later = _by_integer(left, "Z_PK"), _by_integer(right, "Z_PK")
    if earlier is None or later is None or not earlier.keys() <= later.keys():
        return False
    if any(bag([later[key]]) != bag([row]) for key, row in earlier.items()):
        return False
    return not any(key <= max(earlier, default=0) for key in later.keys() - earlier.keys())


def _counters_advanced(left: Sequence[Any], right: Sequence[Any]) -> bool:
    """Only the primary key counters of the entities an edit writes moved, and only forward."""
    earlier, later = _by_integer(left, "Z_ENT"), _by_integer(right, "Z_ENT")
    if earlier is None or later is None or earlier.keys() != later.keys():
        return False
    for key, row in earlier.items():
        final = later[key]
        if bag([row]) == bag([final]):
            continue
        if row.get("Z_NAME") not in COUNTED_ENTITIES or not _advanced(row, final, "Z_MAX"):
            return False
        if bag([_without(row, {"Z_MAX"})]) != bag([_without(final, {"Z_MAX"})]):
            return False
    return True


def database_preserved(before: Mapping[str, Any], after: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    """Whether the final database snapshot is the initial one plus what ``params["changes"]`` ask for."""
    if not before.get("consistent") or not after.get("consistent"):
        return False
    if set(before["tables"]) != set(after["tables"]):
        return False
    if "export_sources" in before or "export_sources" in after:
        sources = before.get("export_sources")
        if not isinstance(sources, list) or not sources or sources != after.get("export_sources"):
            return False
        if not set(sources) <= set(before["tables"]):
            return False
        if any(before["tables"][source] != after["tables"][source]
               for source in before["tables"] if source not in sources):
            return False
        before = dict(before, tables={source: before["tables"][source] for source in sources})
        after = dict(after, tables={source: after["tables"][source] for source in sources})
    changes = params["changes"]
    audit = _Audit(before, after, changes, DeclaredTiers(params), params["name_format"])
    if not audit.records_preserved() or not audit.tables_preserved():
        return False
    added_lists = sum(change["collection"] == GROUPS and "add" in change for change in changes)
    return len(set(audit.after) - set(audit.before)) == added_lists


@condition("database_consistent")
def _database_is_consistent(side: Collected, params: Mapping[str, Any]) -> bool:
    return side.data.get("db", {}).get("consistent") is True


@register("contacts.database_preserved")
def database_preserved_check(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``original_uids_and_db_fields``: the Contacts database holds the initial records and tables, changed
    only as ``changes`` allow.

    Parameters: ``section``, ``changes``, ``text_tiers``, ``name_format`` (``given_first`` or
    ``family_first``: how the task writes a contact's name). Raises when either snapshot is missing or does
    not have the schema the audit knows.
    """
    before = collected(initial_state(state), params).data["db"]
    after = collected(state, params).data["db"]
    yield check(CHECK, database_preserved(before, after, params))
