"""Guest-only read-only SQLite snapshots. Source DB/WAL/SHM never opened for write.
EventKit reads recurrence only when unmapped in SQLite; no authorization prompts.
No CNContactStore, checkpoint, or immutable mode.
"""

import base64, hashlib, shutil, sqlite3
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import quote


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def atom(value):
    return {"blob": base64.b64encode(value).decode()} if isinstance(value, bytes) else value


def snapshot(paths, destination):
    paths = sorted(map(Path, paths))
    dest = Path(destination)
    dest.mkdir(parents=True, exist_ok=False)
    if not paths or any(not p.is_file() for p in paths):
        raise ValueError("No application database found")

    def family():
        return sorted(
            {
                p
                for main in paths
                for p in (main, Path(str(main) + "-wal"), Path(str(main) + "-shm"))
                if p.exists()
            }
        )

    before = {str(p): digest(p) for p in family()}
    copied = {}
    tables = {}
    for i, main in enumerate(paths):
        folder = dest / str(i)
        folder.mkdir()
        for p in family():
            if p == main or str(p) in (str(main) + "-wal", str(main) + "-shm"):
                shutil.copyfile(p, folder / p.name)
                if digest(folder / p.name) != before[str(p)]:
                    raise ValueError("Copied snapshot hash mismatch")
        copied[str(main)] = folder / main.name
    after = {str(p): digest(p) for p in family()}
    if before != after:
        raise ValueError("Database/WAL/SHM changed during snapshot")
    for main, copy in copied.items():
        con = sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity failed")
            names = [
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            tables[main] = {}
            for name in names:
                cur = con.execute("SELECT * FROM " + quoted(name))
                cols = [d[0] for d in cur.description]
                tables[main][name] = [dict(zip(cols, map(atom, row))) for row in cur.fetchall()]
        finally:
            con.close()
    return {"tables": tables, "source_hashes": before, "consistent": True}


def required(row, keys):
    missing = set(keys) - row.keys()
    if missing:
        raise ValueError("Unsupported database schema: " + ",".join(sorted(missing)))


def calendar_ids(db):
    allcal = []
    events = []
    for source, t in db["tables"].items():
        if "Calendar" not in t or "CalendarItem" not in t:
            raise ValueError("Calendar schema missing")
        for c in t["Calendar"]:
            required(c, ["ROWID", "UUID", "title", "store_id"])
            allcal.append(dict(id=c["UUID"], row=c["ROWID"], name=c["title"], store=c["store_id"], raw=c))
        for e in t["CalendarItem"]:
            required(e, ["unique_identifier", "calendar_id", "summary", "start_date", "end_date"])
            events.append(e)
    return allcal, events


# Only technical replication/timestamps excluded. Unknown business fields survive.
REM_VOLATILE = {
    "Z_OPT",
    "ZCREATIONDATE",
    "ZLASTMODIFIEDDATE",
    "ZMODIFICATIONDATE",
    "ZLASTUSEREDITDATE",
    "ZCKRECORDSYSTEMFIELDS",
    "ZCKSERVERCHANGESTOKEN",
    "Z_FOK_LIST",
    "ZSORTINGINDEX",
    "Z_FOK_PARENTREMINDER",
}


def reminder_local_sources(db, visible_names):
    """Prove My Lists against same-store account FKs, never filenames/names alone.

    Observed in axsweep13's stable seed probe: Local/type=1 and
    LocalInternal/type=5 are distinct accounts; the latter is NOT writable
    task inventory. Unknown/multiple accounts and unmatched lists fail closed.
    This proves source only, not the still-unmapped recurrence schema.
    """
    if db.get("consistent") is not True:
        raise ValueError("Reminders snapshot inconsistent")
    local = {}
    names = []
    accounts_seen = []
    for source, t in db["tables"].items():
        required(t, ["Z_PRIMARYKEY", "ZREMCDOBJECT", "ZREMCDBASELIST", "ZREMCDREMINDER"])
        entities = t["Z_PRIMARYKEY"]
        if len({r["Z_ENT"] for r in entities}) != len(entities):
            raise ValueError("Ambiguous Reminders entity mapping")
        mapping = {r["Z_ENT"]: r["Z_NAME"] for r in entities}
        accounts = [r for r in t["ZREMCDOBJECT"] if mapping.get(r.get("Z_ENT")) == "REMCDAccount"]
        if len(accounts) > 1:
            raise ValueError("Ambiguous Reminders account")
        for row in t["ZREMCDBASELIST"]:
            required(row, ["ZMARKEDFORDELETION"])
            if row["ZMARKEDFORDELETION"] not in (0, 1):
                raise ValueError("Unknown Reminders deletion state")
        active = [r for r in t["ZREMCDBASELIST"] if r["ZMARKEDFORDELETION"] == 0]
        if not accounts:
            if active or t["ZREMCDREMINDER"]:
                raise ValueError("Reminders account missing")
            continue
        a = accounts[0]
        required(
            a,
            ["Z_PK", "ZTYPE", "ZNAME", "ZINACTIVE", "ZMARKEDFORDELETION", "ZDAALLOWSCALENDARADDDELETEMODIFY"],
        )
        kind = (a["ZTYPE"], a["ZNAME"])
        if (
            kind not in ((1, "Local"), (5, "LocalInternal"))
            or a["ZINACTIVE"] != 0
            or a["ZMARKEDFORDELETION"] != 0
            or a["ZDAALLOWSCALENDARADDDELETEMODIFY"] != 1
        ):
            raise ValueError("Local Reminders account unproven")
        accounts_seen.append(kind)
        keys = set()
        for row in active:
            required(
                row,
                ["Z_PK", "Z_ENT", "ZNAME", "ZACCOUNT", "ZPARENTACCOUNT", "ZDAISREADONLY", "ZDAISIMMUTABLE"],
            )
            if row["Z_PK"] in keys:
                raise ValueError("Duplicate Reminders list identity")
            keys.add(row["Z_PK"])
            if (
                mapping.get(row["Z_ENT"]) != "REMCDList"
                or row["ZACCOUNT"] != a["Z_PK"]
                or row["ZPARENTACCOUNT"] != a["Z_PK"]
                or row["ZDAISREADONLY"] != 0
                or row["ZDAISIMMUTABLE"] != 0
                or not row["ZNAME"]
            ):
                raise ValueError("Reminders list/account relationship unproven")
            if kind == (5, "LocalInternal"):
                if row["ZNAME"] != "SiriFoundInApps":
                    raise ValueError("Unknown internal Reminders list")
                continue
            names.append(row["ZNAME"])
            local[(source, row["Z_PK"])] = dict(account=a["Z_PK"], type=a["ZTYPE"], name=a["ZNAME"])
    if accounts_seen.count((1, "Local")) != 1 or accounts_seen.count((5, "LocalInternal")) > 1:
        raise ValueError("Unique Local Reminders account required")
    if len(names) != len(set(names)) or sorted(names) != sorted(visible_names):
        raise ValueError("Reminders DB/AX list inventory mismatch")
    return local


def reminder_uuid(value):
    """Scoring: accept only a native UUID, including snapshot's 16-byte BLOB."""
    from uuid import UUID

    try:
        if isinstance(value, dict) and set(value) == {"blob"}:
            return str(UUID(bytes=base64.b64decode(value["blob"], validate=True)))
        if isinstance(value, str):
            parsed = UUID(value)
            if str(parsed) != value.lower():
                raise ValueError("Noncanonical UUID")
            return str(parsed)
    except (ValueError, TypeError, AttributeError):
        pass
    raise ValueError("Recurrence field not mapped: invalid reminder UUID")


def eventkit_recurrence():
    """Guest-only PyObjC read; existing authorization only, all calendars/completed."""
    import threading

    try:
        import EventKit as E

        status = int(E.EKEventStore.authorizationStatusForEntityType_(E.EKEntityTypeReminder))
        if status != int(E.EKAuthorizationStatusAuthorized):
            raise ValueError("EventKit reminder authorization is not already authorized")
        store = E.EKEventStore.alloc().init()
        done = threading.Event()
        result = []
        errors = []

        def receive(rows):
            try:
                if rows is None:
                    raise ValueError("EventKit returned no fetch result")
                result.extend(list(rows))
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()

        predicate = store.predicateForRemindersInCalendars_(None)
        if predicate is None:
            raise ValueError("EventKit reminder predicate unavailable")
        request = store.fetchRemindersMatchingPredicate_completion_(predicate, receive)
        if not done.wait(8):
            if request is not None:
                store.cancelFetchRequest_(request)
            raise ValueError("EventKit reminder fetch timed out")
        if errors:
            raise ValueError("EventKit reminder fetch failed") from errors[0]
        records = []
        for row in result:
            value = row.hasRecurrenceRules()
            # Do not turn nil, unexpected values or read errors into false.
            if type(value) is not bool:
                raise ValueError("EventKit recurrence is not a boolean")
            records.append((reminder_uuid(row.calendarItemIdentifier()), value))
        return records
    except Exception as exc:
        raise ValueError("Recurrence field not mapped: " + str(exc)) from exc


def reminder_recurrence(db):
    """Scoring: bijection of all active DB rows and EK objects, including completed."""
    db_ids = {}
    keys = set()
    for source, tables in db["tables"].items():
        for row in tables["ZREMCDREMINDER"]:
            if row.get("ZMARKEDFORDELETION") not in (0, 1):
                raise ValueError("Recurrence field not mapped: unknown deletion state")
            if row["ZMARKEDFORDELETION"]:
                continue
            uid = reminder_uuid(row.get("ZIDENTIFIER") or row.get("ZDACALENDARITEMUNIQUEIDENTIFIER"))
            other = row.get("ZDACALENDARITEMUNIQUEIDENTIFIER")
            if other is not None and reminder_uuid(other) != uid:
                raise ValueError("Recurrence field not mapped: conflicting DB UUIDs")
            key = (source, row["Z_PK"])
            if uid in db_ids or key in keys:
                raise ValueError("Recurrence field not mapped: duplicate DB identity")
            db_ids[uid] = key
            keys.add(key)
    ek = {}
    for uid, value in eventkit_recurrence():
        uid = reminder_uuid(uid)
        if uid in ek or type(value) is not bool:
            raise ValueError("Recurrence field not mapped: duplicate EK UUID or invalid boolean")
        ek[uid] = value
    if db_ids.keys() != ek.keys():
        raise ValueError(
            "Recurrence field not mapped: DB/EventKit UUID inventory mismatch "
            + "(DB="
            + str(len(db_ids))
            + ", EK="
            + str(len(ek))
            + ")"
        )
    return {key: ek[uid] for uid, key in db_ids.items()}


def reminders(db, local_lists):
    lists = []
    items = []
    ek_recurrence = None
    for source, t in db["tables"].items():
        if "ZREMCDREMINDER" not in t or "ZREMCDBASELIST" not in t:
            raise ValueError("Reminders schema missing")
        bypk = {}
        for row in t["ZREMCDBASELIST"]:
            required(row, ["Z_PK", "ZNAME", "ZMARKEDFORDELETION"])
            # Deleted and system lists are kept in raw audit; only active named lists project as lists.
            if row["ZMARKEDFORDELETION"] or not row["ZNAME"]:
                continue
            uid = row.get("ZIDENTIFIER") or row.get("ZCKIDENTIFIER") or str(row["Z_PK"])
            uid = source.rsplit("/", 1)[-1] + ":" + str(uid)
            bypk[row["Z_PK"]] = uid
            islocal = (
                (source, row["Z_PK"]) in local_lists
                if isinstance(local_lists, dict)
                else row["ZNAME"] in local_lists
            )
            lists.append(
                dict(
                    id=uid,
                    name=row["ZNAME"],
                    source="local" if islocal else "other",
                    source_type=0 if islocal else -1,
                    writable=islocal,
                )
            )
            if islocal and isinstance(local_lists, dict):
                lists[-1]["source_proof"] = local_lists[(source, row["Z_PK"])]
        for row in t["ZREMCDREMINDER"]:
            required(
                row,
                [
                    "Z_PK",
                    "ZTITLE",
                    "ZNOTES",
                    "ZLIST",
                    "ZDUEDATE",
                    "ZALLDAY",
                    "ZPRIORITY",
                    "ZCOMPLETED",
                    "ZCOMPLETIONDATE",
                    "ZMARKEDFORDELETION",
                    "ZICSURL",
                ],
            )
            if row["ZMARKEDFORDELETION"]:
                continue
            if row["ZLIST"] not in bypk:
                raise ValueError("Unmapped reminder list")
            due = None
            if row["ZDUEDATE"] is not None:
                d = datetime.fromtimestamp(row["ZDUEDATE"] + 978307200, timezone.utc)
                due = dict(
                    year=d.year,
                    month=d.month,
                    day=d.day,
                    hour=None if row["ZALLDAY"] else d.hour,
                    minute=None if row["ZALLDAY"] else d.minute,
                    second=None if row["ZALLDAY"] else d.second,
                )
            recurrence_cols = [k for k in row if "RECURRENCE" in k]
            if recurrence_cols:
                recurrence = any(row[k] not in (None, 0, "", False) for k in recurrence_cols)
            else:
                if ek_recurrence is None:
                    ek_recurrence = reminder_recurrence(db)
                recurrence = ek_recurrence[(source, row["Z_PK"])]
            uid = row.get("ZIDENTIFIER") or row.get("ZCKIDENTIFIER") or str(row["Z_PK"])
            uid = source.rsplit("/", 1)[-1] + ":" + str(uid)
            # Preserve all unrelated reminder business fields including deleted/completed rows in audit.
            omitted = REM_VOLATILE | {
                "Z_PK",
                "Z_ENT",
                "ZIDENTIFIER",
                "ZCKIDENTIFIER",
                "ZTITLE",
                "ZTITLEDOCUMENT",
                "ZNOTES",
                "ZNOTESDOCUMENT",
                "ZPRIORITY",
                "ZDUEDATE",
                "ZALLDAY",
                "ZDISPLAYDATE",
                "ZDISPLAYDATEISALLDAY",
                "ZDUEDATEDELTAALERTSDATA",
            }
            extra = {k: v for k, v in row.items() if k not in omitted}
            alarms = []
            for ar in t.get("ZREMCDDUEDATEDELTAALERT", []):
                owner = ar.get("ZREMINDER")
                if owner == row["Z_PK"]:
                    alarms.append(
                        {
                            k: v
                            for k, v in ar.items()
                            if k not in REM_VOLATILE | {"Z_PK", "Z_ENT", "ZREMINDER"}
                        }
                    )
            items.append(
                dict(
                    id=uid,
                    calendar=bypk[row["ZLIST"]],
                    title=row["ZTITLE"] or "",
                    notes=row["ZNOTES"] or "",
                    url=row["ZICSURL"],
                    due=due,
                    start=row.get("ZSTARTDATE"),
                    priority=row["ZPRIORITY"],
                    completed=bool(row["ZCOMPLETED"]),
                    completion=row["ZCOMPLETIONDATE"],
                    alarms=alarms,
                    recurrence=recurrence,
                    extra=extra,
                )
            )
    return dict(complete=True, query="all-including-completed", calendars=lists, items=items)


def contact_entity(row, tables):
    entities = [
        e
        for e in tables.get("Z_PRIMARYKEY", [])
        if e.get("Z_ENT") == row.get("Z_ENT") and row.get("Z_ENT") is not None
    ]
    if len(entities) > 1:
        raise ValueError("Ambiguous Contacts entity mapping")
    return entities[0].get("Z_NAME") if entities else None


def contact_auxiliary_record(row, tables):
    """Explicit non-card entities are audited, never projected as contacts.

    Unknown entities and nameless people are not inferred to be auxiliary.
    The evaluator preserves distribution configuration verbatim. A note may
    change only when its same-source owner and exact requested text are proved.
    """
    entity = contact_entity(row, tables)
    if entity not in {"ABCDNote", "ABCDDistributionListConfig", "CNCDContainer"}:
        return False
    if type(row.get("Z_PK")) is not int or row["Z_PK"] <= 0:
        raise ValueError("Contacts auxiliary primary key missing")
    if any(row.get(k) for k in ("ZFIRSTNAME", "ZLASTNAME", "ZNAME", "ZORGANIZATION")):
        raise ValueError("Contacts auxiliary contains contact identity fields")
    if entity == "CNCDContainer":
        # axsweep13/probe/seed_db_probe.json: explicit local all-contacts
        # container, not a card. Keep the whole row under auxiliary identity:
        # the existing evaluator compares auxiliary rows verbatim.
        required(row, ["ZUNIQUEID", "ZTYPE", "ZISALL", "ZREMOTELOCATION", "ZINFO"])
        if (
            not isinstance(row["ZUNIQUEID"], str)
            or not row["ZUNIQUEID"].endswith(":ABContainer")
            or row["ZTYPE"] != 0
            or row["ZISALL"] != 1
            or row["ZREMOTELOCATION"] != "local"
        ):
            raise ValueError("Unproven Contacts container")
        metadata = {
            "Z_PK",
            "Z_ENT",
            "Z_OPT",
            "ZCREATIONDATEYEAR",
            "ZDISPLAYFLAGS",
            "ZIOSLEGACYIDENTIFIER",
            "ZMODIFICATIONDATEYEAR",
            "ZSYNCSTATUS",
            "ZGUARDIANFLAGS",
            "ZISALL",
            "ZTYPE",
            "ZINFO",
            "ZCREATIONDATE",
            "ZCREATIONDATEYEARLESS",
            "ZMODIFICATIONDATE",
            "ZMODIFICATIONDATEYEARLESS",
            "ZUNIQUEID",
            "ZREMOTELOCATION",
            "ZSERIALNUMBER",
        }
        if any(v is not None for k, v in row.items() if k not in metadata):
            raise ValueError("Contacts container contains contact business fields")
        info = [r for r in tables.get("ZABCDRECORD", []) if r.get("Z_PK") == row["ZINFO"]]
        if (
            len(info) != 1
            or contact_entity(info[0], tables) != "ABCDInfo"
            or info[0].get("ZCONTAINER2") != row["Z_PK"]
        ):
            raise ValueError("Contacts container/info relationship unproven")
    return True


def contact_system_record(row, tables):
    """Only an explicit CoreData entity mapping proves a row is system metadata.
    Blank names alone never suffice. Keep the entire row in the DB audit.
    """
    if contact_entity(row, tables) != "ABCDInfo":
        return False
    required(row, ["Z_PK", "Z_ENT"])
    if row["Z_PK"] is None:
        raise ValueError("Contacts metadata primary key missing")
    if any(row.get(k) for k in ("ZFIRSTNAME", "ZLASTNAME", "ZNAME", "ZORGANIZATION", "ZNOTE")):
        raise ValueError("Contacts metadata contains contact business fields")
    return True


def contact_records(db):
    """Stable audit identities; metadata need not have a contact UID."""
    result = {}
    for source, tables in db["tables"].items():
        for row in tables["ZABCDRECORD"]:
            system = contact_system_record(row, tables)
            if system:
                key = (source, "ABCDInfo", row["Z_PK"])
            elif contact_auxiliary_record(row, tables):
                key = (source, "auxiliary:" + contact_entity(row, tables), row["Z_PK"])
            else:
                if not row.get("ZUNIQUEID"):
                    raise ValueError("Contacts UID missing")
                key = (source, "contact", row["ZUNIQUEID"])
            if key in result:
                raise ValueError("Duplicate Contacts record identity")
            result[key] = row
    return result


def contact_ids(db, names=None):
    """Project only sources proved by visible/exported names when supplied.

    Nonparticipating sources remain in the original snapshot for strict raw
    preservation. Within a participating source the complete inventory is still
    required; an unrecognized nameless row is never silently discarded.
    """
    contacts = []
    groups = []
    for source, t in db["tables"].items():
        if names is not None and not any(
            (r.get("ZLASTNAME") or "") + (r.get("ZFIRSTNAME") or "") in names
            for r in t.get("ZABCDRECORD", [])
        ):
            continue
        rows = t.get("ZABCDRECORD")
        if rows is None:
            raise ValueError("Contacts ZABCDRECORD schema missing")
        auxiliary_keys = set()
        for row in rows:
            if contact_system_record(row, t):
                continue
            if contact_auxiliary_record(row, t):
                if row["Z_PK"] in auxiliary_keys:
                    raise ValueError("Duplicate Contacts auxiliary identity")
                auxiliary_keys.add(row["Z_PK"])
                continue
            required(row, ["Z_PK", "ZUNIQUEID", "ZFIRSTNAME", "ZLASTNAME"])
            if not row["ZUNIQUEID"]:
                raise ValueError("Contacts UID missing")
            # Full source identity is stable across snapshots and disambiguates
            # AddressBook-v22.abcddb in root and Sources/<UUID> directories.
            # Escape both components so a literal ':' cannot create collisions.
            identity = quote(source, safe="/") + ":" + quote(row["ZUNIQUEID"], safe="")
            record = dict(
                id=identity,
                source=source,
                first=row["ZFIRSTNAME"] or "",
                last=row["ZLASTNAME"] or "",
                raw=row,
            )
            if record["first"] or record["last"]:
                contacts.append(record)
            elif row.get("ZNAME"):
                record["name"] = row["ZNAME"]
                groups.append(record)
            else:
                # Report schema identity, not contact data. Offline sweep logs
                # lacked this evidence; a blank name never proves system data.
                raise ValueError(
                    "Unnamed/unknown contact record; cannot silently omit"
                    + "; entity="
                    + repr(contact_entity(row, t))
                    + "; Z_ENT="
                    + repr(row.get("Z_ENT"))
                    + "; Z_PK="
                    + repr(row.get("Z_PK"))
                )
    if len({r["id"] for r in contacts + groups}) != len(contacts + groups):
        raise ValueError("Duplicate contacts IDs")
    return contacts, groups
