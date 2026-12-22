"""Join EventKit recurrence to the native store projection."""

import copy
import re
import base64
import uuid
from common.core import ActionError
from reminders.diagnostics import require, verify_equal

UUID = re.compile(
    r"(?:^|[/ :])([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)


def native_uuid(value):
    if isinstance(value, dict):
        require(set(value) == {"blob"}, "identity.blob", "exact store.atom blob", code="INVALID_OUTPUT")
        try:
            raw = base64.b64decode(value["blob"], validate=True)
            decoded = str(uuid.UUID(bytes=raw)).upper()
        except Exception:
            require(False, "identity.blob", "16-byte UUID", code="INVALID_OUTPUT")
        return decoded
    m = UUID.search(str(value))
    require(m is not None, "identity.uuid", "native UUID", code="INVALID_OUTPUT")
    return m.group(1).upper()


IDENTITY_COLUMNS = ("ZIDENTIFIER", "ZCKIDENTIFIER", "ZDACALENDARITEMUNIQUEIDENTIFIER", "ZEXTERNALIDENTIFIER")


def identity_candidates(row):
    """Column-labelled native UUID evidence; no name fallback or byte-order guessing."""
    out = {}
    for key in IDENTITY_COLUMNS:
        if row.get(key) is None:
            continue
        try:
            out[key] = native_uuid(row[key])
        except ActionError:
            continue  # Non-UUID external IDs remain in raw evidence.
    require(bool(out), "identity.candidates", "at least one native UUID", code="INVALID_OUTPUT")
    return out


def guard_object_entities(tables):
    """Scoring: do not represent unmapped live child objects as empty alarms/URL."""
    entities = tables["Z_PRIMARYKEY"]
    require(
        len({r["Z_ENT"] for r in entities}) == len(entities),
        "objects.entities",
        "unique entity map",
        code="AMBIGUOUS",
    )
    mapping = {r["Z_ENT"]: r["Z_NAME"] for r in entities}
    for row in tables["ZREMCDOBJECT"]:
        entity = mapping.get(row.get("Z_ENT"))
        require(
            type(row.get("ZMARKEDFORDELETION")) is int and row["ZMARKEDFORDELETION"] in (0, 1),
            "objects.deletion",
            "known deletion state",
            code="INVALID_OUTPUT",
        )
        if row["ZMARKEDFORDELETION"] == 1:
            continue
        # Accounts are separately proved by reminder_local_sources. Historical
        # delete/move records retain their full audit rows, never grant ownership.
        require(
            entity
            in (
                "REMCDAccount",
                "REMCDAuxiliaryReminderChangeDeleteInfo",
                "REMCDAuxiliaryReminderChangeMoveInfo",
            ),
            "objects.unmapped",
            "no unmapped live reminder child entity",
            code="INVALID_OUTPUT",
        )


def verify_eventkit_fields(db, ek):
    require(isinstance(ek, dict), "eventkit.evidence", "complete native evidence", code="INVALID_OUTPUT")
    records = joined_records(db, ek)
    for source, tables in db["tables"].items():
        for row in tables["ZREMCDREMINDER"]:
            if row["ZMARKEDFORDELETION"]:
                continue
            r = records[(source, row["Z_PK"])]
            require(
                type(r.get("has_alarms")) is bool and isinstance(r.get("alarms"), list),
                "eventkit.alarms",
                "explicit alarm evidence",
                code="INVALID_OUTPUT",
            )
            verify_equal(r["has_alarms"], bool(r["alarms"]), "eventkit.alarm_count")
            # Alarm projection needs real trigger mapping; nonempty fails closed.
            verify_equal(False, r["has_alarms"], "eventkit.unmapped_alarms")
            require(
                "url" in r and (r["url"] is None or isinstance(r["url"], str)),
                "eventkit.url",
                "explicit URL evidence",
                code="INVALID_OUTPUT",
            )
            verify_equal(row["ZICSURL"], r["url"], "eventkit.url_crosscheck")


def db_identity_map(db):
    """Preserve legacy serialized IDs while joining raw BLOB UUIDs independently."""
    result = {}
    for source, tables in db["tables"].items():
        for table in ("ZREMCDBASELIST", "ZREMCDREMINDER"):
            for row in tables[table]:
                if row["ZMARKEDFORDELETION"]:
                    continue
                value = row.get("ZIDENTIFIER") or row.get("ZCKIDENTIFIER")
                if value is None:
                    continue  # legacy system IDs may be PK-only; never grant writable scope from this.
                key = source.rsplit("/", 1)[-1] + ":" + str(value)
                require(key not in result, "identity.serialized", "unique legacy native ID", code="AMBIGUOUS")
                result[key] = list(identity_candidates(row).values())
    return result


def joined_records(db, ek):
    """Join exact native UUID + calendar UUID, never title; inventory must be bijective."""
    require(ek.get("complete") is True, "eventkit.complete", True, code="INVALID_OUTPUT")
    records = ek["items"]
    used = set()
    out = {}
    for source, tables in db["tables"].items():
        lists = {x["Z_PK"]: x for x in tables["ZREMCDBASELIST"]}
        for row in tables["ZREMCDREMINDER"]:
            require(row["ZMARKEDFORDELETION"] in (0, 1), "deletion", "0 or 1", code="INVALID_OUTPUT")
            if row["ZMARKEDFORDELETION"]:
                continue
            uids = set(identity_candidates(row).values())
            group = lists[row["ZLIST"]]
            gid = native_uuid(group.get("ZIDENTIFIER") or group.get("ZCKIDENTIFIER"))
            hits = [
                (i, r)
                for i, r in enumerate(records)
                if uids.intersection(r["uuids"]) and gid == r["calendar_uuid"]
            ]
            require(
                len(hits) == 1, "eventkit.join", "one UUID and calendar match", len(hits), code="AMBIGUOUS"
            )
            i, r = hits[0]
            require(
                i not in used and type(r["has_recurrence"]) is bool and type(r["rule_count"]) is int,
                "eventkit.recurrence",
                "unique boolean and rule count",
                code="INVALID_OUTPUT",
            )
            verify_equal(r["has_recurrence"], r["rule_count"] > 0, "eventkit.rules")
            used.add(i)
            out[(source, row["Z_PK"])] = r
    require(
        len(used) == len(records), "eventkit.inventory", "all live reminders joined", code="INVALID_OUTPUT"
    )
    return out


def join_recurrence(db, ek):
    return {key: row["has_recurrence"] for key, row in joined_records(db, ek).items()}


def project(db, local, recurrence, store, ek=None):
    """recurrence keys are (full source, PK); raw audit remains unchanged.
    Reuse old field/date/extra/alarm semantics exactly. Synthetic bridge column is
    removed from extra; original unknown fields remain. Missing evidence is an error.
    """
    require(db.get("consistent") is True, "db.consistent", True, code="INVALID_OUTPUT")
    verify_eventkit_fields(db, ek)
    adapted = copy.deepcopy(db)
    synthetic = set()
    expected = set()
    for source, tables in adapted["tables"].items():
        guard_object_entities(tables)
        for alarm in tables.get("ZREMCDDUEDATEDELTAALERT", []):
            require(
                "ZREMINDER" in alarm and type(alarm["ZREMINDER"]) is int,
                "alarms.mapping",
                "mapped alarm owner; identifier schema needs evidence",
                code="INVALID_OUTPUT",
            )
        for row in tables["ZREMCDREMINDER"]:
            require(row["ZMARKEDFORDELETION"] in (0, 1), "deletion", "0 or 1", code="INVALID_OUTPUT")
            if row["ZMARKEDFORDELETION"]:
                continue
            require(
                row.get("ZDUEDATEDELTAALERTSDATA") is None,
                "alarms.embedded",
                "no unmapped embedded alarm data",
                code="INVALID_OUTPUT",
            )
            key = (source, row["Z_PK"])
            expected.add(key)
            require(
                key in recurrence and type(recurrence[key]) is bool,
                "recurrence.evidence",
                "explicit bool for every live PK",
                code="INVALID_OUTPUT",
            )
            cols = [k for k in row if "RECURRENCE" in k]
            if cols:
                verify_equal(
                    any(row[k] not in (None, 0, "", False) for k in cols),
                    recurrence[key],
                    "recurrence.crosscheck",
                )
            else:
                row["ZRECURRENCE_SETUP_PORT_BRIDGE"] = int(recurrence[key])
                synthetic.add(
                    source.rsplit("/", 1)[-1]
                    + ":"
                    + str(row.get("ZIDENTIFIER") or row.get("ZCKIDENTIFIER") or row["Z_PK"])
                )
    verify_equal(sorted(expected), sorted(recurrence), "recurrence.inventory")
    result = store.reminders(adapted, local)
    for item in result["items"]:
        if item["id"] in synthetic:
            item["extra"].pop("ZRECURRENCE_SETUP_PORT_BRIDGE")
    return result


def differences(old, new, path="$"):
    """All fields, list order, types, null and absence are significant."""
    if type(old) is not type(new):
        return [path + ":type"]
    if isinstance(old, dict):
        result = [path + "." + k + ":missing" for k in sorted(old.keys() ^ new.keys())]
        for k in sorted(old.keys() & new.keys()):
            result += differences(old[k], new[k], path + "." + k)
        return result
    if isinstance(old, list):
        result = [] if len(old) == len(new) else [path + ":length"]
        for i, (a, b) in enumerate(zip(old, new)):
            result += differences(a, b, path + "[" + str(i) + "]")
        return result
    return [] if old == new else [path + ":value"]


def legacy_availability(old):
    """Do not fabricate native fields from a failed real collection receipt."""
    require(isinstance(old, dict), "legacy", "collector object")
    if old.get("collect_ok") is not True or "native" not in old.get("batch3", {}):
        return dict(available=False, reason="No reference data", fields=[])
    native = old["batch3"]["native"]
    require(
        native.get("complete") is True, "legacy.complete", "complete native inventory", code="INVALID_OUTPUT"
    )
    return dict(available=True, native=native)
