"""Ensure-only Reminders scripting adapter. No credentials or remote transport."""

import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from common.core import ActionError, read_json, timeout_value, dumps
from reminders.diagnostics import require, verify_equal, run_action, attach
from common.executor import ScriptRunner
from common.normalize import line_endings
from reminders.collect_new import join_recurrence, project, native_uuid, db_identity_map, joined_records
from reminders.native import store_module, matches

HERE = Path(__file__).parent
PROTECTED = {"SiriFoundInApps", "Scheduled Reminders"}


def exact(p, keys):
    require(isinstance(p, dict) and set(p) == set(keys), "params", "exact documented fields")


def validate(p, action):
    keys = {
        "ensure_list": {"account", "name"},
        "ensure_reminder": {"account", "list", "name", "body", "allday", "priority"},
        "snapshot": set(),
        "reset_declared": {"lists"},
        "restore_ui": {"list", "reminder"},
    }
    exact(p, keys[action])
    if action.startswith("ensure"):
        require(p["account"] == "default_local", "account", "default_local")
        require(isinstance(p["name"], str) and bool(p["name"]), "name", "nonempty string")
        require((p.get("list") or p["name"]) not in PROTECTED, "scope", "user list", code="SCOPE_VIOLATION")
    if action == "ensure_reminder":
        require(
            isinstance(p["list"], str) and bool(p["list"]) and isinstance(p["body"], str),
            "reminder",
            "text fields",
        )
        require(
            type(p["priority"]) is int and p["priority"] in (0, 5),
            "priority",
            "0 or 5 for these initial states",
        )
        if p["allday"] is not None:
            exact(p["allday"], {"date", "timezone", "offset"})
            try:
                d = date.fromisoformat(p["allday"]["date"])
                z = ZoneInfo(p["allday"]["timezone"])
                value = datetime(d.year, d.month, d.day, 12, tzinfo=z).isoformat()
                valid = value.endswith(p["allday"]["offset"]) and len(p["allday"]["offset"]) == 6
            except Exception:
                valid = False
            require(valid, "allday", "ISO date + IANA timezone + explicit valid offset")
    if action == "reset_declared":
        require(isinstance(p["lists"], list), "reset", "explicit list manifest")
        for x in p["lists"]:
            exact(x, {"account_id", "id", "name", "child_ids"})
            require(
                all(isinstance(x[k], str) and x[k] for k in ("account_id", "id", "name"))
                and isinstance(x["child_ids"], list)
                and all(isinstance(v, str) for v in x["child_ids"]),
                "reset",
                "native IDs",
            )
            require(x["name"] not in PROTECTED, "reset.system", "user objects", code="SCOPE_VIOLATION")
        require(len({x["id"] for x in p["lists"]}) == len(p["lists"]), "reset.ids", "unique IDs")
    if action == "restore_ui":
        require(
            isinstance(p["list"], str)
            and p["list"] not in PROTECTED
            and (p["reminder"] is None or isinstance(p["reminder"], str)),
            "ui",
            "list and optional reminder",
        )


def date_readback(db, ek):
    """Setup-only evidence; explicit fields prevent incorrect scores.

    ZDUEDATE is an Apple-epoch storage value, decoded using the unchanged
    benchmark DB convention. ZALLDAY determines whether clock fields exist;
    no JXA timestamp is an expected value. Missing evidence never means null.
    """
    records = joined_records(db, ek)
    result = {}
    for source, tables in db["tables"].items():
        for row in tables["ZREMCDREMINDER"]:
            if row["ZMARKEDFORDELETION"]:
                continue
            require(
                "ZDUEDATE" in row and type(row.get("ZALLDAY")) is int and row["ZALLDAY"] in (0, 1),
                "snapshot.date_fields",
                "explicit ZDUEDATE and ZALLDAY 0/1",
                code="INVALID_OUTPUT",
            )
            value = row["ZDUEDATE"]
            all_day = row["ZALLDAY"] == 1
            require(
                value is None or type(value) in (int, float),
                "snapshot.due_date",
                "null or numeric ZDUEDATE",
                code="INVALID_OUTPUT",
            )
            try:
                due = None if value is None else datetime.fromtimestamp(value + 978307200, timezone.utc)
            except (ValueError, OverflowError, OSError):
                require(False, "snapshot.due_date", "readable calendar date", code="INVALID_OUTPUT")
            alarm = records[(source, row["Z_PK"])]
            require(
                type(alarm.get("has_alarms")) is bool and isinstance(alarm.get("alarms"), list),
                "snapshot.alarm_fields",
                "explicit hasAlarms and alarms",
                code="INVALID_OUTPUT",
            )
            verify_equal(False, alarm["has_alarms"], "snapshot.has_alarms")
            verify_equal([], alarm["alarms"], "snapshot.alarms")
            key = (
                source.rsplit("/", 1)[-1]
                + ":"
                + str(row.get("ZIDENTIFIER") or row.get("ZCKIDENTIFIER") or row["Z_PK"])
            )
            result[key] = dict(
                due_date=None if due is None else due.date().isoformat(),
                all_day=all_day,
                time={
                    k: None if due is None or all_day else getattr(due, k)
                    for k in ("hour", "minute", "second")
                },
                has_alarms=alarm["has_alarms"],
                alarms=alarm["alarms"],
            )
    return result


class Adapter:
    def __init__(self, runner, timeout_s=10, store=None):
        self.runner = runner
        self.timeout = timeout_value(timeout_s)
        self.store = store
        self.phases = []

    def call(self, script, data, phase):
        start = time.monotonic()
        try:
            result = self.runner.call(
                HERE / script,
                data,
                language="Python" if script.endswith(".py") else "JavaScript",
                timeout_s=self.timeout,
            )
            if isinstance(result, dict) and set(result) == {"evidence_error"}:
                err = result["evidence_error"]
                raise ActionError(**err)
            return result
        except ActionError as e:
            e.detail["step"] = phase + "." + e.detail["step"]
            raise attach(e)
        finally:
            self.phases.append(dict(phase=phase, elapsed_ms=round(1000 * (time.monotonic() - start), 3)))

    def snapshot(self, phase="readback"):
        script = self.call("scripts.js", {"op": "snapshot"}, phase)
        raw = self.call("native.py", {"op": "snapshot"}, phase)
        local = {(x["source"], x["pk"]): x["proof"] for x in raw["local"]}
        dates = date_readback(raw["db"], raw["ek"])
        recurrence = join_recurrence(raw["db"], raw["ek"])
        native = project(raw["db"], local, recurrence, self.store or store_module(), raw["ek"])
        identity_map = db_identity_map(raw["db"])
        lists = []
        items = []
        for c in native["calendars"]:
            if not c["writable"]:
                continue
            require(c["id"] in identity_map, "snapshot.list.uuid", "raw DB UUID", code="INVALID_OUTPUT")
            candidates = [l for l in script["lists"] if native_uuid(l["id"]) in identity_map[c["id"]]]
            require(len(candidates) == 1, "snapshot.list", "unique DB/JXA list join", code="AMBIGUOUS")
            l = candidates[0]
            ek = [e for e in raw["ek"]["calendars"] if e["uuid"] == native_uuid(l["id"])]
            require(
                len(ek) == 1 and ek[0]["local"] is True and ek[0]["writable"] is True,
                "snapshot.local",
                "EK local writable + collect21 source proof",
                code="SCOPE_VIOLATION",
            )
            require(
                l["account_id"] == script["default_account_id"],
                "snapshot.account",
                "default account proven local",
                code="SCOPE_VIOLATION",
            )
            lists.append(dict(l, native_id=c["id"], source_proof=c["source_proof"]))
            for n in native["items"]:
                if n["calendar"] != c["id"]:
                    continue
                require(
                    n["id"] in identity_map, "snapshot.reminder.uuid", "raw DB UUID", code="INVALID_OUTPUT"
                )
                matches = [
                    r
                    for r in script["items"]
                    if native_uuid(r["id"]) in identity_map[n["id"]] and r["list_id"] == l["id"]
                ]
                require(len(matches) == 1, "snapshot.reminder", "unique DB/JXA reminder", code="AMBIGUOUS")
                r = dict(matches[0])
                # Scoring: only the documented absent-note bridge maps None to empty.
                if r["body"] is None:
                    r["body"] = ""
                # JXA remind_me/due/allday_raw/allday remain diagnostic only.
                require(
                    n["id"] in dates,
                    "snapshot.date_identity",
                    "joined DB date evidence",
                    code="INVALID_OUTPUT",
                )
                r["date_readback"] = dates[n["id"]]
                verify_equal(
                    [n["title"], line_endings(n["notes"]), n["priority"], n["completed"]],
                    [r["name"], line_endings(r["body"]), r["priority"], r["completed"]],
                    "snapshot.crosscheck",
                )
                items.append(dict(r, native=n))
        require(
            len({r["id"] for r in items}) == len(items) and len(items) == len(script["items"]),
            "snapshot.inventory",
            "all JXA reminders joined",
            code="INVALID_OUTPUT",
        )
        return dict(
            account_id=script["default_account_id"],
            default_list_id=script["default_list_id"],
            lists=sorted(lists, key=lambda x: x["id"]),
            items=sorted(items, key=lambda x: x["id"]),
            native=native,
            ui=raw["ui"],
            protected={
                s: t
                for s, t in raw["db"]["tables"].items()
                if not any(a.get("ZTYPE") == 1 and a.get("ZNAME") == "Local" for a in t["ZREMCDOBJECT"])
            },
        )

    @staticmethod
    def unique(rows, key, missing=False):
        hits = [x for x in rows if all(x[k] == v for k, v in key.items())]
        require(len(hits) <= 1, "identity", "unique object", len(hits), code="AMBIGUOUS")
        require(bool(hits) or missing, "identity", "existing parent", code="SCOPE_VIOLATION")
        return hits[0] if hits else None

    @staticmethod
    def expected(p):
        due = None
        if p["allday"] is not None:
            d = date.fromisoformat(p["allday"]["date"])
            due = dict(year=d.year, month=d.month, day=d.day, hour=None, minute=None, second=None)
        return dict(
            title=p["name"],
            notes=line_endings(p["body"]),
            due=due,
            start=None,
            priority=p["priority"],
            completed=False,
            completion=None,
            url=None,
            alarms=[],
            recurrence=False,
            flagged=False,
            date_readback=dict(
                due_date=None if p["allday"] is None else p["allday"]["date"],
                all_day=p["allday"] is not None,
                time=dict(hour=None, minute=None, second=None),
                has_alarms=False,
                alarms=[],
            ),
        )

    @staticmethod
    def business(r):
        n = r["native"]
        return dict(
            {
                k: (line_endings(n[k]) if k == "notes" else n[k])
                for k in (
                    "title",
                    "notes",
                    "due",
                    "start",
                    "priority",
                    "completed",
                    "completion",
                    "url",
                    "alarms",
                    "recurrence",
                )
            },
            flagged=r["flagged"],
            date_readback=r["date_readback"],
        )

    @staticmethod
    def preserve(before, after, removed=(), added=()):
        # Preserve complete old semantic records, including unknown extra fields and system lists.
        for section in ("calendars", "items"):
            b = [r for r in before["native"][section] if r["id"] not in removed]
            a = [r for r in after["native"][section] if r["id"] not in added]
            verify_equal(
                sorted(b, key=lambda r: r["id"]), sorted(a, key=lambda r: r["id"]), "preservation." + section
            )
        verify_equal(before["protected"], after["protected"], "preservation.system_tables")
        for section in ("lists", "items"):

            def identity(r):
                return r["native_id"] if section == "lists" else r["native"]["id"]

            b = [r for r in before[section] if identity(r) not in removed]
            a = [r for r in after[section] if identity(r) not in added]
            verify_equal(b, a, "preservation.script_" + section)

    def perform(self, action, p):
        validate(p, action)
        before = self.snapshot("before")
        if action == "snapshot":
            return dict(snapshot=before, phases=self.phases)
        changed = False
        added = []
        removed = []
        ui_restore = None
        if action == "ensure_list":
            found = self.unique(
                before["lists"], {"account_id": before["account_id"], "name": p["name"]}, True
            )
            if found is None:
                self.call(
                    "scripts.js", dict(op=action, account_id=before["account_id"], name=p["name"]), "write"
                )
                changed = True
            after = self.snapshot()
            new = self.unique(after["lists"], {"account_id": before["account_id"], "name": p["name"]})
            if changed:
                added = [new["native_id"]]
        elif action == "ensure_reminder":
            parent = self.unique(before["lists"], {"account_id": before["account_id"], "name": p["list"]})
            found = self.unique(before["items"], {"list_id": parent["id"], "name": p["name"]}, True)
            expected = self.expected(p)
            if found is not None and dumps(self.business(found)) != dumps(expected):
                raise ActionError(
                    "CONFLICT",
                    "ensure.before",
                    expected,
                    self.business(found),
                    "Same identity with different content; nothing was written",
                    diag={"command": "ensure.before", "property": "reminder.business"},
                )
            if found is None:
                self.call(
                    "scripts.js",
                    dict(
                        op=action,
                        account_id=before["account_id"],
                        list_id=parent["id"],
                        name=p["name"],
                        body=line_endings(p["body"]),
                        priority=p["priority"],
                        allday=p["allday"],
                    ),
                    "write",
                )
                changed = True
            after = self.snapshot()
            new = self.unique(after["items"], {"list_id": parent["id"], "name": p["name"]})
            verify_equal(expected, self.business(new), "ensure.readback")
            if changed:
                added = [new["native"]["id"]]
        elif action == "reset_declared":
            # Validate entire manifest before any deletion; missing IDs are idempotent.
            targets = []
            for x in p["lists"]:
                require(
                    x["id"] != before["default_list_id"],
                    "reset.default",
                    "preserve default list",
                    code="SCOPE_VIOLATION",
                )
                l = self.unique(before["lists"], {"id": x["id"]}, True)
                if l is None:
                    require(
                        not any(
                            y["name"] == x["name"] and y["account_id"] == x["account_id"]
                            for y in before["lists"]
                        ),
                        "reset.replaced",
                        "no same-key replacement",
                        code="SCOPE_VIOLATION",
                    )
                    continue
                verify_equal([x["account_id"], x["name"]], [l["account_id"], l["name"]], "reset.identity")
                children = [r for r in before["items"] if r["list_id"] == l["id"]]
                verify_equal(sorted(x["child_ids"]), sorted(r["id"] for r in children), "reset.children")
                targets.append((x, l, children))
            for x, l, children in targets:
                self.call(
                    "scripts.js",
                    dict(op=action, account_id=x["account_id"], list_id=x["id"], child_ids=x["child_ids"]),
                    "write",
                )
                removed += [l["native_id"]] + [r["native"]["id"] for r in children]
                changed = True
                # Independent readback after EACH deletion, even for multi-list reset.
                interim = self.snapshot()
                require(
                    not any(y["id"] == x["id"] for y in interim["lists"]),
                    "reset.readback",
                    "deleted list absent",
                    code="VERIFY_MISMATCH",
                )
            after = self.snapshot()
        else:
            l = self.unique(before["lists"], {"name": p["list"], "account_id": before["account_id"]})
            r = (
                None
                if p["reminder"] is None
                else self.unique(before["items"], {"list_id": l["id"], "name": p["reminder"]})
            )
            ui = before["ui"]
            ready = (
                ui["frontmost"] == "com.apple.reminders"
                and ui["selected_lists"] == [p["list"]]
                and not ui["dialogs"]
                and bool(ui["windows"])
                and r is None
            )
            if not ready:
                self.call(
                    "scripts.js",
                    dict(
                        op="show",
                        account_id=l["account_id"],
                        list_id=l["id"],
                        reminder_id=None if r is None else r["id"],
                    ),
                    "write",
                )
                ui_restore = self.call("native.py", dict(op="settle_ui", list=p["list"]), "ui.settle")
            after = self.snapshot()
            ui = after["ui"]
            verify_equal("com.apple.reminders", ui["frontmost"], "ui.frontmost")
            if ui["selected_lists"] != [p["list"]]:
                raise ActionError(
                    "AX_MISSING" if not ui["selected_lists"] else "VERIFY_MISMATCH",
                    "ui.selection",
                    [p["list"]],
                    ui["selected_lists"],
                    diag={"unreadable": ui.get("unreadable", [])},
                )
            verify_equal([], ui["dialogs"], "ui.dialogs")
            require(bool(ui["windows"]), "ui.window", "visible window", code="VERIFY_MISMATCH")
            if r is not None:
                if not any(
                    matches(n, "AXValue", p["reminder"]) and matches(n, "AXRole", "AXTextField")
                    for n in ui["nodes"]
                ):
                    raise ActionError(
                        "AX_MISSING",
                        "ui.record",
                        "visible target record",
                        diag={"unreadable": ui.get("unreadable", [])},
                    )
            changed = not ready
        start = time.monotonic()
        self.preserve(before, after, removed, added)
        self.phases.append(dict(phase="compare", elapsed_ms=round(1000 * (time.monotonic() - start), 3)))
        return dict(changed=changed, snapshot=after, phases=self.phases, ui_restore=ui_restore)


def dispatch(request, runner, store=None):
    exact(request, {"schema", "action", "params", "timeout_s"})
    require(type(request["schema"]) is int and request["schema"] == 1, "schema", 1)
    action = request["action"]
    require(
        action
        in [
            "reminders." + x
            for x in ("ensure_list", "ensure_reminder", "reset_declared", "snapshot", "restore_ui")
        ],
        "action",
        "documented reminders action",
    )
    return Adapter(runner, request["timeout_s"], store).perform(action.split(".")[1], request["params"])


def main(argv, stream=sys.stdout, executor=None):
    try:
        require(len(argv) == 1, "arguments", "one JSON input")
        data = read_json(argv[0])
        requests = data["actions"] if isinstance(data, dict) and "actions" in data else [data]
        require(isinstance(requests, list) and bool(requests), "actions", "nonempty action list")
        runner = ScriptRunner(Path(argv[0]).resolve().parent, executor)
    except Exception as exc:
        return run_action("reminders.input", lambda reason=exc: (_ for _ in ()).throw(reason), stream)
    for request in requests:
        rc = run_action(
            request.get("action", "reminders.invalid") if isinstance(request, dict) else "reminders.invalid",
            lambda: dispatch(request, runner),
            stream,
        )
        if rc:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
