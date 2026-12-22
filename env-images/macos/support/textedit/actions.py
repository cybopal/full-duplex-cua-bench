"""TextEdit public scripting adapter. Validation categories are in README.md."""

from pathlib import Path, PurePosixPath
import fnmatch
import time
from common.core import ActionError, require, verify_equal, dumps, timeout_value
from common.normalize import line_endings

HERE = Path(__file__).resolve().parent
BUNDLE = "com.apple.TextEdit"
DOC_KEYS = {"name", "path", "modified", "text"}


def safe_path(value):
    require(
        isinstance(value, str) and value.startswith("/Users/admin/QA/"),
        "path.scope",
        "explicit guest QA file",
        code="SCOPE_VIOLATION",
    )
    p = PurePosixPath(value)
    require(".." not in p.parts and str(p) == value, "path.canonical", "canonical absolute path")
    require(
        not any(
            fnmatch.fnmatch(x.lower(), pat)
            for x in p.parts
            for pat in (".codex", "auth*.json", "token", "codex-home*", "codex_home*")
        ),
        "path.credentials",
        "noncredential path",
        code="PATH_FORBIDDEN",
    )
    return value


def read_path(value):
    """Read-only path guard; no setup QA restriction. Category: credential leakage."""
    for candidate in (Path(value), Path(value).resolve()):
        require(
            not any(
                fnmatch.fnmatch(x.lower(), pat)
                for x in candidate.parts
                for pat in (".codex", "auth*.json", "token", "codex-home*", "codex_home*")
            ),
            "read.credentials",
            "noncredential path",
            code="PATH_FORBIDDEN",
        )
    return value


def empty_untitled(d):
    return d == {"name": "Untitled", "path": None, "text": "", "modified": False}


def document(d):
    require(
        isinstance(d, dict) and set(d) == DOC_KEYS, "document.fields", sorted(DOC_KEYS), code="INVALID_OUTPUT"
    )
    require(
        type(d["name"]) is str
        and type(d["text"]) is str
        and type(d["modified"]) is bool
        and (d["path"] is None or type(d["path"]) is str),
        "document.types",
        "typed document",
        code="INVALID_OUTPUT",
    )
    return dict(d, text=line_endings(d["text"]))


def validate_snapshot(s):
    require(
        isinstance(s, dict) and set(s) == {"running", "frontmost", "documents", "windows"},
        "snapshot.fields",
        "running/frontmost/documents/windows",
        code="INVALID_OUTPUT",
    )
    require(
        type(s["running"]) is bool
        and type(s["frontmost"]) is bool
        and isinstance(s["documents"], list)
        and isinstance(s["windows"], list),
        "snapshot.types",
        "typed snapshot",
        code="INVALID_OUTPUT",
    )
    s = dict(s, documents=[document(x) for x in s["documents"]])
    ids = []
    for w in s["windows"]:
        require(
            set(w) == {"id", "name", "index", "visible"}
            and type(w["id"]) is int
            and type(w["index"]) is int
            and type(w["name"]) is str
            and type(w["visible"]) is bool,
            "window.fields",
            "native id/name/index/visible",
            code="INVALID_OUTPUT",
        )
        ids.append(w["id"])
    require(len(ids) == len(set(ids)), "window.identity", "unique native IDs", code="AMBIGUOUS")
    return s


class TextEdit:
    def __init__(self, runner, timeout_s=10):
        self.runner = runner
        self.timeout = timeout_value(timeout_s)
        self.phases = []

    def timed(self, phase, function):
        start = time.monotonic()
        try:
            return function()
        except ActionError as e:
            e.detail["step"] = phase + "." + e.detail["step"]
            raise
        finally:
            self.phases.append({"phase": phase, "elapsed_ms": round((time.monotonic() - start) * 1000, 3)})

    def call(self, op, **params):
        return self.runner.call(HERE / "textedit.js", dict(op=op, **params), timeout_s=self.timeout)

    def read(self, phase="readback"):
        return self.timed(phase, lambda: validate_snapshot(self.call("snapshot")))

    def compare(self, wanted, actual, step):
        return self.timed("compare", lambda: verify_equal(wanted, actual, step))

    def snapshot(self, p):
        require(p == {}, "snapshot.params", {})
        return {"snapshot": self.read()}

    def setup_spec(self, p):
        require(set(p) == {"front_path", "documents"}, "setup.params", "front_path/documents")
        expected = [document(d) for d in p["documents"]]
        for d in expected:
            safe_path(d["path"])
            require(d["modified"] is False, "setup.saved", "saved initial document")
        paths = [d["path"] for d in expected]
        require(
            bool(paths) and len(set(paths)) == len(paths) and p["front_path"] == paths[-1],
            "setup.paths",
            "unique paths in original open order, last frontmost",
        )
        return expected, paths

    def guest(self, op, paths):
        return self.runner.call(
            HERE / "setup_guest.py", {"op": op, "paths": paths}, language="Python", timeout_s=self.timeout
        )

    def verify_setup(self, p):
        """Independent read-only success gate; prevents incorrect scoring."""
        expected, paths = self.setup_spec(p)
        actual = self.read()
        self.compare(sorted(expected, key=dumps), sorted(actual["documents"], key=dumps), "setup.documents")
        self.compare(True, actual["running"], "setup.running")
        self.compare(len(expected), len(actual["windows"]), "setup.window_count")
        disk = self.timed("readback", lambda: self.guest("disk", paths))
        self.compare([{"path": d["path"], "text": d["text"]} for d in expected], disk["disk"], "setup.disk")
        ax = self.timed(
            "readback",
            lambda: self.runner.call(
                HERE / "ax_read.py", {"terminal": True}, language="Python", timeout_s=self.timeout
            ),
        )
        self.compare(None, ax.get("terminal_unavailable", "missing"), "setup.terminal")
        self.compare(
            {"frontmost": True, "front_path": p["front_path"], "dialogs": []},
            {k: ax.get(k) for k in ("frontmost", "front_path", "dialogs")},
            "setup.ax",
        )
        self.compare(sorted(paths), sorted((w["path"] for w in ax["windows"]), key=dumps), "setup.ax_paths")
        return {"snapshot": actual, "ax": ax, "disk": disk["disk"]}

    def ensure_setup(self, p):
        expected, paths = self.setup_spec(p)
        self.closed_empty_count = 0
        # No TextEdit JXA (including snapshot/Application construction) before this.
        self.timed("write", lambda: self.guest("launch_files", paths))
        # Wait for the requested document sequence to finish, then clean up.
        self.timed("write", lambda: self.call("setup_open", paths=paths))
        before = self.read("before")
        extras = []
        for d in before["documents"]:
            if d["path"] in paths:
                self.compare(expected[paths.index(d["path"])], d, "setup.existing")
            else:
                # Validate ALL unexpected documents before closing even one blank.
                require(
                    d["path"] is None and d["modified"] is False and d["text"] == "",
                    "setup.unexpected",
                    "only pathless unmodified empty extras",
                    code="SCOPE_VIOLATION",
                )
                extras.append(d)
        if extras:
            result = self.timed(
                "write", lambda: self.call("setup_close_empty", documents=before["documents"], paths=paths)
            )
            self.closed_empty_count = result["closed_empty_count"]
            self.compare(len(extras), self.closed_empty_count, "setup.closed_count")
        result = self.verify_setup(p)
        return dict(result, changed=True, closed_empty_count=self.closed_empty_count)

    def ensure_document(self, p):
        require(set(p) == {"path", "text", "modified"}, "ensure.params", "path/text/modified")
        safe_path(p["path"])
        require(
            type(p["text"]) is str and p["modified"] is False, "ensure.initial", "text and modified=false"
        )
        expected = {
            "path": p["path"],
            "text": line_endings(p["text"]),
            "modified": False,
            "name": PurePosixPath(p["path"]).name,
        }
        before = self.read("before")
        hits = [d for d in before["documents"] if d["path"] == p["path"]]
        require(len(hits) <= 1, "ensure.identity", "unique path", len(hits), code="AMBIGUOUS")
        if hits and dumps(hits[0]) != dumps(expected):
            raise ActionError("CONFLICT", "ensure.before", expected, hits[0])
        if not hits:
            self.timed("write", lambda: self.call("open", path=p["path"]))
        after = self.read()
        self.compare([expected], [d for d in after["documents"] if d["path"] == p["path"]], "ensure.readback")
        # Existing documents must survive, with all business fields intact.
        for d in before["documents"]:
            self.compare(before["documents"].count(d), after["documents"].count(d), "ensure.preserve")
        # Only empty, unsaved windows introduced by this very open can be closed.
        # No title-only deletion: pass native window ID and exact document state.
        old_ids = {w["id"] for w in before["windows"]}
        extras = [d for d in after["documents"] if d not in before["documents"] and d["path"] is None]
        for d in extras:
            require(
                d["text"] == "" and d["modified"] is False and d["name"] == "Untitled",
                "ensure.extra",
                "new empty Untitled",
                code="SCOPE_VIOLATION",
            )
            matches = [w for w in after["windows"] if w["name"] == d["name"] and w["id"] not in old_ids]
            require(
                len(matches) == 1 and sum(x["name"] == d["name"] for x in after["documents"]) == 1,
                "ensure.extra_id",
                "unique newly created native window",
                code="AMBIGUOUS",
            )
            self.timed("write", lambda: self.call("close_new_empty", window_id=matches[0]["id"], expected=d))
            fresh = self.read()
            wanted = [x for x in after["documents"] if x is not d]
            self.compare(
                sorted(wanted, key=dumps), sorted(fresh["documents"], key=dumps), "ensure.empty_closed"
            )
            self.compare(
                sorted(w["id"] for w in after["windows"] if w["id"] != matches[0]["id"]),
                sorted(w["id"] for w in fresh["windows"]),
                "ensure.windows_preserved",
            )
            after = fresh
        wanted = before["documents"] + ([] if hits else [expected])
        self.compare(
            sorted(wanted, key=dumps), sorted(after["documents"], key=dumps), "ensure.full_inventory"
        )
        return {"changed": not bool(hits), "snapshot": after}

    def reset_declared(self, p):
        require(set(p) == {"documents"}, "reset.params", "documents")
        require(isinstance(p["documents"], list), "reset.documents", "list")
        declared = []
        for x in p["documents"]:
            require(set(x) == {"id", "document"}, "reset.entry", "id/document")
            d = document(x["document"])
            safe_path(d["path"])
            require(
                x["id"] == d["path"] and d["modified"] is False,
                "reset.ownership",
                "native path ID and saved document",
                code="SCOPE_VIOLATION",
            )
            declared.append(d)
        require(
            len({d["path"] for d in declared}) == len(declared),
            "reset.unique",
            "distinct native paths",
            code="AMBIGUOUS",
        )
        before = self.read("before")
        targets = []
        for d in declared:
            hits = [x for x in before["documents"] if x["path"] == d["path"]]
            require(len(hits) <= 1, "reset.identity", "unique path", code="AMBIGUOUS")
            if hits:
                self.compare([d], hits, "reset.scope")
                targets.append(d)
        # Validate the entire scope before closing any document.
        if targets:
            self.timed("write", lambda: self.call("close_declared", documents=targets))
        after = self.read()
        wanted = [x for x in before["documents"] if x not in targets]
        self.compare(sorted(wanted, key=dumps), sorted(after["documents"], key=dumps), "reset.readback")
        return {"changed": bool(targets), "snapshot": after}

    def close_empty_untitled(self, state):
        """Converge declared UI after interruption; never discard a nonempty draft."""
        extras = [d for d in state["documents"] if empty_untitled(d)]
        if not extras:
            return state, False
        matches = [w for w in state["windows"] if w["name"] == "Untitled"]
        require(
            len(extras) == 1
            and len(matches) == 1
            and sum(d["name"] == "Untitled" for d in state["documents"]) == 1,
            "ui.empty_identity",
            "unique exact empty Untitled and native window ID",
            code="AMBIGUOUS",
        )
        self.timed(
            "write", lambda: self.call("close_new_empty", window_id=matches[0]["id"], expected=extras[0])
        )
        fresh = self.read()
        self.compare(
            sorted([d for d in state["documents"] if not empty_untitled(d)], key=dumps),
            sorted(fresh["documents"], key=dumps),
            "ui.empty_closed",
        )
        self.compare(
            sorted(w["id"] for w in state["windows"] if w["id"] != matches[0]["id"]),
            sorted(w["id"] for w in fresh["windows"]),
            "ui.windows_preserved",
        )
        return fresh, True

    def ensure_ui(self, p):
        require(set(p) == {"front_path", "documents"}, "ui.params", "front_path/documents")
        safe_path(p["front_path"])
        require(isinstance(p["documents"], list), "ui.documents", "list")
        expected = [document(d) for d in p["documents"]]
        for d in expected:
            safe_path(d["path"])
        require(
            len({d["path"] for d in expected}) == len(expected),
            "ui.identity",
            "unique declared paths",
            code="AMBIGUOUS",
        )
        require(p["front_path"] in [d["path"] for d in expected], "ui.front", "declared path")
        before = self.read("before")
        self.compare(
            sorted(expected, key=dumps),
            sorted([d for d in before["documents"] if not empty_untitled(d)], key=dumps),
            "ui.inventory",
        )
        before, closed_before = self.close_empty_untitled(before)
        # Open existing document brings it forward without changing content.
        ax = self.timed(
            "before",
            lambda: self.runner.call(HERE / "ax_read.py", {}, language="Python", timeout_s=self.timeout),
        )
        changed = not (before["frontmost"] and ax.get("front_path") == p["front_path"])
        if changed:
            self.timed("write", lambda: self.call("activate_document", path=p["front_path"]))
        after = self.read()
        after, closed_after = self.close_empty_untitled(after)
        self.compare(sorted(expected, key=dumps), sorted(after["documents"], key=dumps), "ui.documents")
        ax = self.timed(
            "readback",
            lambda: self.runner.call(HERE / "ax_read.py", {}, language="Python", timeout_s=self.timeout),
        )
        self.compare(
            {"frontmost": True, "front_path": p["front_path"], "dialogs": []},
            {k: ax.get(k) for k in ("frontmost", "front_path", "dialogs")},
            "ui.ax",
        )
        self.compare(
            sorted(d["path"] for d in expected),
            sorted((w["path"] for w in ax["windows"]), key=dumps),
            "ui.ax_inventory",
        )
        return {"changed": changed or closed_before or closed_after, "snapshot": after, "ax": ax}


def dispatch(request, runner):
    require(
        isinstance(request, dict) and set(request) == {"schema", "action", "params", "timeout_s"},
        "request.fields",
        "schema/action/params/timeout_s",
    )
    require(type(request["schema"]) is int and request["schema"] == 1, "request.schema", 1)
    require(
        request["action"]
        in {
            "textedit.ensure_document",
            "textedit.reset_declared",
            "textedit.snapshot",
            "textedit.ensure_ui",
            "textedit.ensure_setup",
            "textedit.verify_setup",
        },
        "request.action",
        "known TextEdit action",
    )
    require(isinstance(request["params"], dict), "request.params", "object")
    app = TextEdit(runner, request["timeout_s"])
    result = getattr(app, request["action"].split(".")[1])(request["params"])
    result["phases"] = app.phases
    return result
