"""Records of the Contacts database and what identifies each of them.

The table ``ZABCDRECORD`` of a source holds contacts and lists next to rows of other entities: the store's
metadata, the all-contacts container, note and list-configuration rows. ``Z_PRIMARYKEY`` names the entity of
a row. A contact or list is identified by its unique id, every other row by its entity and primary key.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

RECORDS_TABLE = "ZABCDRECORD"
ENTITY_TABLE = "Z_PRIMARYKEY"
SYSTEM_ENTITY, NOTE_ENTITY, CONTAINER_ENTITY = "ABCDInfo", "ABCDNote", "CNCDContainer"
AUXILIARY_ENTITIES = frozenset({NOTE_ENTITY, "ABCDDistributionListConfig", CONTAINER_ENTITY})
# Kinds of a record identity ``(source, kind, id)``: the system entity, ``auxiliary:<entity>``, or a contact.
AUXILIARY = "auxiliary:"
CONTACT = "contact"
IDENTITY_COLUMNS = ("ZFIRSTNAME", "ZLASTNAME", "ZNAME", "ZORGANIZATION")
# Columns the all-contacts container may fill; anything else would make it a contact.
CONTAINER_COLUMNS = frozenset({
    "Z_PK", "Z_ENT", "Z_OPT", "ZCREATIONDATEYEAR", "ZDISPLAYFLAGS", "ZIOSLEGACYIDENTIFIER",
    "ZMODIFICATIONDATEYEAR", "ZSYNCSTATUS", "ZGUARDIANFLAGS", "ZISALL", "ZTYPE", "ZINFO", "ZCREATIONDATE",
    "ZCREATIONDATEYEARLESS", "ZMODIFICATIONDATE", "ZMODIFICATIONDATEYEARLESS", "ZUNIQUEID", "ZREMOTELOCATION",
    "ZSERIALNUMBER"})

RecordKey = tuple


def _entity(row: Mapping[str, Any], tables: Mapping[str, Any]) -> Any:
    entities = [e for e in tables.get(ENTITY_TABLE, [])
                if e.get("Z_ENT") == row.get("Z_ENT") and row.get("Z_ENT") is not None]
    if len(entities) > 1:
        raise ValueError("ambiguous entity mapping")
    return entities[0].get("Z_NAME") if entities else None


def _require_columns(row: Mapping[str, Any], columns: Sequence[str]) -> None:
    missing = set(columns) - row.keys()
    if missing:
        raise ValueError("unsupported database schema: " + ",".join(sorted(missing)))


def _is_system_record(row: Mapping[str, Any], tables: Mapping[str, Any]) -> bool:
    if _entity(row, tables) != SYSTEM_ENTITY:
        return False
    _require_columns(row, ["Z_PK", "Z_ENT"])
    if row["Z_PK"] is None:
        raise ValueError("metadata record without a primary key")
    if any(row.get(column) for column in IDENTITY_COLUMNS + ("ZNOTE",)):
        raise ValueError("metadata record with contact fields")
    return True


def _is_auxiliary_record(row: Mapping[str, Any], tables: Mapping[str, Any]) -> bool:
    entity = _entity(row, tables)
    if entity not in AUXILIARY_ENTITIES:
        return False
    if type(row.get("Z_PK")) is not int or row["Z_PK"] <= 0:
        raise ValueError("auxiliary record without a primary key")
    if any(row.get(column) for column in IDENTITY_COLUMNS):
        raise ValueError("auxiliary record with contact identity fields")
    if entity == CONTAINER_ENTITY:
        _require_columns(row, ["ZUNIQUEID", "ZTYPE", "ZISALL", "ZREMOTELOCATION", "ZINFO"])
        if (not isinstance(row["ZUNIQUEID"], str) or not row["ZUNIQUEID"].endswith(":ABContainer")
                or row["ZTYPE"] != 0 or row["ZISALL"] != 1 or row["ZREMOTELOCATION"] != "local"):
            raise ValueError("not the local all-contacts container")
        if any(value is not None for column, value in row.items() if column not in CONTAINER_COLUMNS):
            raise ValueError("container with contact fields")
        info = [r for r in tables.get(RECORDS_TABLE, []) if r.get("Z_PK") == row["ZINFO"]]
        if len(info) != 1 or _entity(info[0], tables) != SYSTEM_ENTITY or info[0].get("ZCONTAINER2") != row["Z_PK"]:
            raise ValueError("container without its metadata record")
    return True


def records_by_identity(db: Mapping[str, Any]) -> dict[RecordKey, Mapping[str, Any]]:
    """``{(source, kind, id): row}`` for every record: contacts and lists by unique id, system and auxiliary
    rows by primary key. Raises on a row that fits none of these or on a repeated identity."""
    result: dict[RecordKey, Mapping[str, Any]] = {}
    for source, tables in db["tables"].items():
        for row in tables[RECORDS_TABLE]:
            if _is_system_record(row, tables):
                key = (source, SYSTEM_ENTITY, row["Z_PK"])
            elif _is_auxiliary_record(row, tables):
                key = (source, AUXILIARY + _entity(row, tables), row["Z_PK"])
            else:
                if not row.get("ZUNIQUEID"):
                    raise ValueError("record without a unique id")
                key = (source, CONTACT, row["ZUNIQUEID"])
            if key in result:
                raise ValueError("repeated record identity")
            result[key] = row
    return result
