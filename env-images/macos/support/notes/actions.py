"""Application actions. Check purposes are declared in README before the action catalog."""

import html
from pathlib import Path
import time
from common.actions import ensure_record
from common.core import ActionError, require, verify_equal, timeout_value, read_json, write_json
from common.ui import menu_click, dismiss_dialog
from common.normalize import line_endings
from .model import (
    exact,
    string,
    native,
    single,
    account,
    folder,
    business,
    preserved,
    canonical_business,
    diagnosed,
)

HERE = Path(__file__).resolve().parent
BUNDLE = "com.apple.Notes"


class Notes:
    def __init__(self, runner, timeout_s=10):
        self.runner = runner
        self.timeout = timeout_value(timeout_s)
        self.phases = []
        self.unreadable = []
        self.read_deadline = None

    def read_timeout(self):
        if self.read_deadline is None:
            return self.timeout
        remaining = self.read_deadline - time.monotonic()
        require(remaining > 0, "pin.completion", "same-note fresh menu within 3 seconds", code="TIMEOUT")
        return min(self.timeout, remaining)

    def call(self, op, phase="readback", **params):
        start = time.monotonic()
        try:
            return self.runner.call(HERE / "notes.js", dict(op=op, **params), timeout_s=self.read_timeout())
        except ActionError as exc:
            exc.detail["step"] = phase + "." + exc.detail["step"]
            raise
        finally:
            self.phases.append(dict(phase=phase, elapsed_ms=round((time.monotonic() - start) * 1000, 3)))

    def ax(self, op, **params):
        start = time.monotonic()
        try:
            worker = (
                "pin_ui.py" if op == "selected" else "folder_ui.py" if op == "create_folder" else "read_ax.py"
            )
            result = self.runner.call(
                HERE / worker, dict(op=op, **params), language="Python", timeout_s=self.read_timeout()
            )
            self.unreadable.extend(result.get("unreadable", []))
            return {k: v for k, v in result.items() if k != "unreadable"}
        except ActionError as exc:
            exc.detail["step"] = "readback.ax." + exc.detail["step"]
            raise
        finally:
            self.phases.append(
                dict(phase="readback.ax", elapsed_ms=round((time.monotonic() - start) * 1000, 3))
            )

    def ui_runner(self, pin=None):
        owner = self

        class Timed:
            def call(self, *args, **kwargs):
                start = time.monotonic()
                try:
                    # Keep common dismiss_dialog's before/after contract, but use
                    # the same minimal Notes marker reader for its single press.
                    if len(args) > 1 and args[1].get("op") == "dialog":
                        args = (HERE / "read_ax.py", dict(args[1], op="dismiss_dialog"), *args[2:])
                    if len(args) > 1 and args[1].get("op") == "menu" and pin is not None:
                        verify_equal({"ids": [pin["id"]]}, owner.call("selection"), "selection.before_press")
                        args = (HERE / "pin_ui.py", dict(pin, op="pin_menu"), *args[2:])
                    result = owner.runner.call(*args, **kwargs)
                    owner.unreadable.extend(result.get("unreadable", []))
                    return result
                except ActionError as exc:
                    exc.detail["step"] = "write.ui." + exc.detail["step"]
                    raise
                finally:
                    owner.phases.append(
                        dict(phase="write.ui", elapsed_ms=round((time.monotonic() - start) * 1000, 3))
                    )

        return Timed()

    def read(self):
        return native(self.call("snapshot"))

    def locate(self, s, p):
        a = account(s, p["account"])
        f = folder(s, a, p["folder"])
        require(f is not None, "note.folder", "existing folder", code="CONFLICT")
        n = single(
            [n for n in s["notes"] if n["folder_id"] == f["id"] and n["name"] == p["title"]],
            "note.identity",
            True,
        )
        return a, f, n

    def ensure_folder(self, p):
        exact(p, ("account", "name"))
        string(p["account"], "account")
        string(p["name"], "name")
        latest = None
        before = None

        def read():
            nonlocal latest, before
            latest = self.read()
            if before is None:
                before = latest
            a = account(latest, p["account"])
            f = folder(latest, a, p["name"])
            if f:
                require(not f["shared"], "folder.scope", "unshared folder", code="SCOPE_VIOLATION")
            return [dict(account=p["account"], name=f["name"])] if f else []

        def create():
            # A GUI New Folder has no account argument. Refuse another account
            # before the UI write so the original local task scope is preserved.
            verify_equal(1, len(latest["accounts"]), "folder.ui_account_count")
            verify_equal("On My Mac", p["account"], "folder.ui_account")
            self.call("activate", "write.ui")
            self.ax("create_folder", name=p["name"])

        result = ensure_record(p, read, create)
        a = account(latest, p["account"])
        f = folder(latest, a, p["name"])
        preserved(before, latest, folder_ids=[f["id"]])
        return dict(changed=result["changed"], snapshot=latest)

    def ensure_note(self, p):
        exact(p, ("account", "folder", "title", "text", "reuse_empty_seed"))
        for k in ("account", "folder", "title", "text"):
            string(p[k], k, empty=k == "text")
        require(type(p["reuse_empty_seed"]) is bool, "note.reuse", "boolean")
        verify_equal(p["text"], line_endings(p["text"]), "note.expected_lf")
        verify_equal(p["title"], p["text"].split("\n")[0], "note.title")
        expected = {k: p[k] for k in ("account", "folder", "title", "text")}
        latest = None
        before = None
        touched = []

        def read():
            nonlocal latest, before
            latest = self.read()
            if before is None:
                before = latest
            a, f, n = self.locate(latest, p)
            require(
                not f["shared"] and f["name"] != "Recently Deleted",
                "note.scope",
                "active unshared folder",
                code="SCOPE_VIOLATION",
            )
            if n:
                require(
                    not n["shared"] and not n["protected"],
                    "note.scope",
                    "unshared unprotected note",
                    code="SCOPE_VIOLATION",
                )
            return [business(latest, n)] if n else []

        def create():
            a, f, _ = self.locate(latest, p)
            body = "".join(
                "<div>" + (html.escape(line, quote=True) if line else "<br>") + "</div>"
                for line in p["text"].split("\n")
            )
            self.call("create_note", "write", account=p["account"], folder_id=f["id"], html=body)

        # Only the strictly empty default seed is declared for removal. Persist its
        # native ID BEFORE mutations so an interrupted soft delete can be resumed.
        seed_plan = None
        journal = Path(self.runner.work_dir) / "notes-empty-seed.json"
        if p["reuse_empty_seed"]:
            before = self.read()
            latest = before
            a = account(before, p["account"])
            default = single(
                [f for f in before["folders"] if f["id"] == a["default_folder_id"]], "seed.default"
            )
            verify_equal("Notes", default["name"], "seed.default")
            if journal.exists():
                seed_plan = read_json(journal)
                exact(seed_plan, ("request", "reset"))
                verify_equal(expected, seed_plan["request"], "seed.declaration")
                reset = seed_plan["reset"]
                exact(reset, ("account", "account_id", "notes", "folders"))
                verify_equal(p["account"], reset["account"], "seed.account")
                verify_equal([], reset["folders"], "seed.no_folder_deletion")
                require(
                    type(reset["notes"]) is list and len(reset["notes"]) == 1,
                    "seed.declaration",
                    "one exact seed ID",
                )
                declared = reset["notes"][0]
                exact(declared, ("id", "folder", "title", "text"))
                verify_equal(
                    dict(folder="Notes", title="New Note", text=""),
                    {k: declared[k] for k in ("folder", "title", "text")},
                    "seed.empty_declaration",
                )
            else:
                seed = single(
                    [
                        n
                        for n in before["notes"]
                        if n["folder_id"] == default["id"] and n["name"] == "New Note"
                    ],
                    "seed.identity",
                    True,
                )
                if seed:
                    require(
                        not seed["shared"] and not seed["protected"],
                        "seed.scope",
                        "unshared unprotected",
                        code="SCOPE_VIOLATION",
                    )
                    require(seed["plaintext"] in ("", "\n"), "seed.empty", "empty seed only", code="CONFLICT")
                    seed_plan = dict(
                        request=expected,
                        reset=dict(
                            account=p["account"],
                            account_id=a["id"],
                            notes=[dict(id=seed["id"], folder="Notes", title="New Note", text="")],
                            folders=[],
                        ),
                    )
                    temp = journal.with_suffix(".pending.json")
                    write_json(temp, seed_plan)
                    temp.replace(journal)
        result = ensure_record(expected, read, create)
        _, _, created = self.locate(latest, p)
        preserved(before, latest, note_ids=[created["id"]])
        if seed_plan:
            # An existing same-title note in Notes is never a recovery candidate.
            cleaned = self.reset_declared(seed_plan["reset"])
            latest = cleaned["snapshot"]
            touched.extend(n["id"] for n in seed_plan["reset"]["notes"])
            result["changed"] = result["changed"] or cleaned["changed"]
            journal.unlink()
        _, _, n = self.locate(latest, p)
        touched.append(n["id"])
        if seed_plan:
            self.preserved_delete(before, latest, touched, [])
        else:
            preserved(before, latest, note_ids=touched)
        return dict(changed=result["changed"], snapshot=latest)

    def select(self, p):
        s = self.read()
        a, f, n = self.locate(s, p)
        require(n is not None, "show.note", "existing note", code="CONFLICT")
        self.call("show", "write.ui", account=p["account"], id=n["id"])
        return n, s

    def selected_state(self, n, s):
        verify_equal({"ids": [n["id"]]}, self.call("selection"), "selection.id")
        b = business(s, n)
        state = self.ax("selected", id=n["id"], folder=b["folder"], title=b["title"], text=b["text"])
        exact(
            state,
            ("folder", "title", "text", "pinned", "windows", "dialogs", "panels"),
            "ax.selected",
            "INVALID_OUTPUT",
        )
        for k in ("folder", "title", "text"):
            verify_equal(b[k], state[k], "ax." + k)
        require(type(state["pinned"]) is bool, "ax.pinned", "boolean", code="INVALID_OUTPUT")
        verify_equal([], state["dialogs"], "ax.dialogs")
        verify_equal(["Notes"], state["windows"], "ax.windows")
        verify_equal(["folders", "notes", "editor"], state["panels"], "ax.panels")
        verify_equal({"ids": [n["id"]]}, self.call("selection"), "selection.stable")
        return {"id": n["id"], "pinned": state["pinned"]}

    def ensure_pinned(self, p):
        exact(p, ("account", "folder", "title", "pinned"))
        require(type(p["pinned"]) is bool, "pin", "boolean")
        n, s = self.select(p)
        b = business(s, n)
        pin = dict(id=n["id"], folder=b["folder"], title=b["title"], text=b["text"], pinned=p["pinned"])
        observations = []

        def readback():
            # First call is the precondition, subsequent samples only observe.
            # Completion = same native ID + exact AX selection/editor + fresh
            # inverse menu title. No sqlite save timing assumption or re-click.
            after = bool(observations)
            deadline = time.monotonic() + 3.0
            previous_deadline = self.read_deadline
            if after:
                self.read_deadline = deadline
            try:
                for attempt in range(8):
                    state = self.selected_state(n, s)
                    observations.append(state)
                    if not after or state["pinned"] == p["pinned"]:
                        return state
                    if attempt == 7 or time.monotonic() >= deadline:
                        return state
                    time.sleep(min(0.1, max(0, deadline - time.monotonic())))
            finally:
                self.read_deadline = previous_deadline

        try:
            result = menu_click(
                self.ui_runner(pin),
                BUNDLE,
                ["File", "Pin Note" if p["pinned"] else "Unpin Note"],
                readback,
                dict(id=n["id"], pinned=p["pinned"]),
                expected_before=dict(id=n["id"], pinned=not p["pinned"]),
                timeout_s=self.timeout,
            )
        except ActionError as exc:
            exc.detail.setdefault("diag", {})["command"] = (
                "opened AX File; id="
                + n["id"]
                + "; observed="
                + ",".join(str(x["pinned"]) for x in observations)
            )
            raise
        result["pin_evidence"] = dict(source="opened AX File menu", id=n["id"], observations=observations)
        preserved(s, self.read())
        return result

    def dismiss_startup(self, p):
        exact(p, ("dialog",))
        self.call("activate", "write.ui")
        try:
            return dismiss_dialog(
                self.ui_runner(),
                p["dialog"],
                lambda: self.ax("dialog", dialog=p["dialog"]),
                timeout_s=self.timeout,
            )
        except ActionError as exc:
            # Scoring: a failed startup observation is never evidence of absence.
            # live1 saw Failure during panel transition; retain all AX diagnostics
            # and fail once so the scheduler can rerun the complete action.
            if (
                exc.detail["code"] == "AX_READ_FAILED"
                and exc.detail.get("diag", {}).get("returncode") == -25200
            ):
                exc.detail["code"] = "AX_STATE_UNSTABLE"
            raise

    def restore_ui(self, p):
        exact(p, ("account", "folder", "title", "pinned"))
        n, s = self.select(p)
        state = self.selected_state(n, s)
        verify_equal(dict(id=n["id"], pinned=p["pinned"]), state, "ui.readback")
        return dict(changed=True, snapshot=state)

    def snapshot(self, p):
        exact(p, ())
        return {"snapshot": self.read()}

    def verify_initial(self, p):
        exact(p, ("account", "initial"))
        s = self.read()
        account(s, p["account"])
        items = []
        # Full app inventory: extra accounts/containers/notes must not be hidden.
        verify_equal(1, len(s["accounts"]), "initial.accounts")
        for n in s["notes"]:
            b = business(s, n)
            self.call("show", "write.ui", account=p["account"], id=n["id"])
            pin = self.selected_state(n, s)["pinned"]
            items.append(
                dict(
                    title=b["title"],
                    text=b["text"],
                    folder=b["folder"],
                    pinned=pin,
                    deleted=b["folder"] == "Recently Deleted",
                )
            )
        got = dict(items=items, groups=[{"name": f["name"]} for f in s["folders"]])
        verify_equal(canonical_business(p["initial"]), canonical_business(got), "initial.full_inventory")
        preserved(s, self.read())
        return {"snapshot": got}

    def preserved_delete(self, before, after, note_ids, folder_ids):
        # Damage prevention: only a lifecycle-created/removed empty trash container
        # may differ, and it must contain no note outside the exact declared IDs.
        changed = set(f["id"] for f in before["folders"]) ^ set(f["id"] for f in after["folders"])
        allowed = list(folder_ids)
        for ident in changed - set(folder_ids):
            source = before if any(f["id"] == ident for f in before["folders"]) else after
            f = single([f for f in source["folders"] if f["id"] == ident], "reset.trash")
            a = account(source, "On My Mac")
            require(
                f["name"] == "Recently Deleted"
                and f["account_id"] == a["id"]
                and f["container_id"] == a["id"]
                and not f["shared"]
                and ident != a["default_folder_id"]
                and all(n["id"] in note_ids for n in source["notes"] if n["folder_id"] == ident)
                and not any(x["container_id"] == ident for x in source["folders"]),
                "reset.trash_lifecycle",
                "only declared notes in lifecycle trash",
                code="SCOPE_VIOLATION",
            )
            allowed.append(ident)
        preserved(before, after, note_ids=note_ids, folder_ids=allowed)

    def reset_declared(self, p):
        exact(p, ("account", "account_id", "notes", "folders"))
        before = self.read()
        a = account(before, p["account"])
        verify_equal(p["account_id"], a["id"], "reset.account_id")
        require(p["account"] == "On My Mac", "reset.account", "local task account", code="SCOPE_VIOLATION")
        targets = {"notes": [], "folders": []}
        for kind, keys in (("notes", ("id", "folder", "title", "text")), ("folders", ("id", "name"))):
            require(type(p[kind]) is list, "reset.declared", "list")
            for declared in p[kind]:
                exact(declared, keys)
                for k in keys:
                    string(declared[k], k, empty=k == "text")
                row = single([r for r in before[kind] if r["id"] == declared["id"]], "reset.id", True)
                if row is None:
                    continue
                require(
                    row["account_id"] == a["id"] and not row["shared"],
                    "reset.owner",
                    "unshared declared account object",
                    code="SCOPE_VIOLATION",
                )
                if kind == "notes":
                    require(
                        not row["protected"], "reset.writable", "unprotected note", code="SCOPE_VIOLATION"
                    )
                    actual = {k: v for k, v in business(before, row).items() if k != "account"}
                    expected = {k: declared[k] for k in ("folder", "title", "text")}
                    if actual["folder"] == "Recently Deleted":
                        expected["folder"] = "Recently Deleted"
                    verify_equal(expected, actual, "reset.key")
                else:
                    verify_equal(declared["name"], row["name"], "reset.key")
                    require(
                        row["id"] != a["default_folder_id"]
                        and row["name"] != "Recently Deleted"
                        and row["container_id"] == a["id"],
                        "reset.system",
                        "declared top-level nondefault user folder",
                        code="SCOPE_VIOLATION",
                    )
                targets[kind].append(row["id"])
            require(
                len({r["id"] for r in p[kind]}) == len(p[kind]),
                "reset.duplicates",
                "unique declared IDs",
                code="AMBIGUOUS",
            )
        for f in targets["folders"]:
            require(
                all(n["id"] in targets["notes"] for n in before["notes"] if n["folder_id"] == f)
                and not any(x["container_id"] == f for x in before["folders"]),
                "reset.children",
                "all children declared",
                code="SCOPE_VIOLATION",
            )
        current = before
        for kind in ("notes", "folders"):
            for ident in targets[kind]:
                self.call(
                    "delete_note" if kind == "notes" else "delete_folder",
                    "write",
                    account=p["account"],
                    id=ident,
                )
                after = self.read()
                remaining = [r for r in after[kind] if r["id"] == ident]
                if kind == "notes" and remaining:
                    original = single([n for n in current["notes"] if n["id"] == ident], "reset.original")
                    require(
                        business(current, original)["folder"] != "Recently Deleted",
                        "reset.delete_progress",
                        "first delete moves active note",
                        code="VERIFY_MISMATCH",
                    )
                    moved = remaining[0]
                    trash = single(
                        [f for f in after["folders"] if f["id"] == moved["folder_id"]], "reset.trash"
                    )
                    require(
                        trash["name"] == "Recently Deleted"
                        and trash["account_id"] == a["id"]
                        and trash["container_id"] == a["id"]
                        and not trash["shared"],
                        "reset.soft_delete",
                        "same-account trash",
                        code="VERIFY_MISMATCH",
                    )
                    verify_equal(dict(original, folder_id=trash["id"]), moved, "reset.soft_delete_identity")
                    self.preserved_delete(current, after, [ident], [])
                    self.call("delete_note", "write", account=p["account"], id=ident)
                    final = self.read()
                    self.preserved_delete(after, final, [ident], [])
                    after = final
                require(
                    not any(r["id"] == ident for r in after[kind]),
                    "reset.readback",
                    "deleted ID absent (including trash)",
                    code="VERIFY_MISMATCH",
                )
                self.preserved_delete(
                    current, after, [ident] if kind == "notes" else [], [ident] if kind == "folders" else []
                )
                current = after
        after = self.read()
        preserved(current, after)
        return dict(changed=bool(targets["notes"] or targets["folders"]), snapshot=after)


@diagnosed
def dispatch(request, runner):
    exact(request, ("schema", "action", "params", "timeout_s"))
    require(type(request["schema"]) is int and request["schema"] == 1, "schema", 1)
    name = request["action"]
    allowed = (
        "ensure_folder",
        "ensure_note",
        "ensure_pinned",
        "dismiss_startup",
        "restore_ui",
        "snapshot",
        "reset_declared",
        "verify_initial",
    )
    require(name in ["notes." + x for x in allowed], "action", "documented Notes action")
    app = Notes(runner, request["timeout_s"])
    start = time.monotonic()
    try:
        result = getattr(app, name.split(".")[1])(request["params"])
    except ActionError as exc:
        if app.unreadable:
            diag = exc.detail.setdefault("diag", {})
            diag["unreadable"] = app.unreadable + diag.get("unreadable", [])
        raise
    elapsed = (time.monotonic() - start) * 1000
    result["unreadable"] = app.unreadable
    result["phases"] = app.phases + [
        dict(phase="compare", elapsed_ms=round(max(0, elapsed - sum(p["elapsed_ms"] for p in app.phases)), 3))
    ]
    return result
