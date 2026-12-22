"""Strict native schema. Checks prevent wrong scoring and out-of-scope writes."""

from common.core import require, verify_equal, dumps
from common.normalize import notes_plaintext


def exact(obj, keys, step="schema", code="INVALID_ARGUMENT"):
    require(isinstance(obj, dict) and set(obj) == set(keys), step, sorted(keys), code=code)


def string(value, step, empty=False):
    require(type(value) is str and (empty or bool(value)), step, "string")


def native(raw):
    exact(raw, ("accounts", "folders", "notes"), "native", "INVALID_OUTPUT")
    fields = {
        "accounts": ("id", "name", "default_folder_id"),
        "folders": ("id", "account_id", "name", "container_id", "shared"),
        "notes": ("id", "account_id", "folder_id", "name", "plaintext", "shared", "protected"),
    }
    out = {}
    for kind, keys in fields.items():
        require(type(raw[kind]) is list, "native.list", "list", code="INVALID_OUTPUT")
        for row in raw[kind]:
            exact(row, keys, "native.record", "INVALID_OUTPUT")
            for key, value in row.items():
                require(
                    type(value) is (bool if key in ("shared", "protected") else str),
                    "native.type",
                    "native field type",
                    code="INVALID_OUTPUT",
                )
            require(bool(row["id"]), "native.id", "native ID", code="INVALID_OUTPUT")
        ids = [x["id"] for x in raw[kind]]
        require(len(ids) == len(set(ids)), "native.ids", "unique IDs", code="AMBIGUOUS")
        out[kind] = sorted(raw[kind], key=lambda x: x["id"])
    aa = {x["id"] for x in out["accounts"]}
    ff = {x["id"]: x for x in out["folders"]}
    for f in out["folders"]:
        require(
            f["account_id"] in aa and f["container_id"] in aa | set(ff),
            "native.parent",
            "known parent",
            code="INVALID_OUTPUT",
        )
    for n in out["notes"]:
        require(
            n["folder_id"] in ff and ff[n["folder_id"]]["account_id"] == n["account_id"],
            "native.note_parent",
            "same account folder",
            code="INVALID_OUTPUT",
        )
    for a in out["accounts"]:
        require(
            a["default_folder_id"] in ff and ff[a["default_folder_id"]]["account_id"] == a["id"],
            "native.default",
            "account default folder",
            code="INVALID_OUTPUT",
        )
    return out


def single(rows, step, absent=False):
    require(len(rows) <= 1, step, "unique identity", len(rows), code="AMBIGUOUS")
    require(absent or bool(rows), step, "existing identity", len(rows), code="CONFLICT")
    return rows[0] if rows else None


def account(s, name):
    return single([a for a in s["accounts"] if a["name"] == name], "account")


def folder(s, a, name):
    # These tasks have top-level folders only; no flattening of a nested name.
    return single(
        [
            f
            for f in s["folders"]
            if f["account_id"] == a["id"] and f["name"] == name and f["container_id"] == a["id"]
        ],
        "folder",
        True,
    )


def business(s, n):
    f = next(f for f in s["folders"] if f["id"] == n["folder_id"])
    a = next(a for a in s["accounts"] if a["id"] == n["account_id"])
    return dict(account=a["name"], folder=f["name"], title=n["name"], text=notes_plaintext(n["plaintext"]))


def preserved(before, after, note_ids=(), folder_ids=()):
    for key, ids in (("accounts", ()), ("folders", folder_ids), ("notes", note_ids)):
        verify_equal(
            [x for x in before[key] if x["id"] not in ids],
            [x for x in after[key] if x["id"] not in ids],
            "preservation." + key,
        )


def canonical_business(value):
    return {"items": sorted(value["items"], key=dumps), "groups": sorted(value["groups"], key=dumps)}


# add context without replacing the common sanitizer or changing error codes.
def error_detail(exc):
    from common.core import ActionError, exception_diag, sanitize_diag

    if isinstance(exc, ActionError):
        detail = dict(exc.detail)
        diag = exception_diag(exc)
        diag["property"] = detail["step"]
        diag.update(detail.get("diag", {}))
        detail["diag"] = sanitize_diag(diag)
        return detail
    return dict(
        code="SCRIPT_FAILED",
        step="notes.python",
        expected=None,
        actual=None,
        message="Internal error; see diag for diagnostics",
        diag=exception_diag(exc),
    )


def diagnosed(operation):
    from functools import wraps
    from common.core import ActionError

    @wraps(operation)
    def invoke(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except ActionError as exc:
            exc.detail = error_detail(exc)
            raise

    return invoke


def run_action(action, operation, stream):
    from common.core import run_action as common_run_action, loads, sanitize_diag

    class DiagnosticStream:
        def write(self, line):
            row = loads(line)
            if not row["ok"] and "diag" not in row["error"]:
                # Includes common action-name validation before operation begins.
                e = row["error"]
                e["diag"] = sanitize_diag(dict(property=e["step"], message=e["message"]))
            return stream.write(dumps(row) + "\n")

        def flush(self):
            stream.flush()

    return common_run_action(action, diagnosed(operation), DiagnosticStream())


def cli_main(operation, argv, stream):
    try:
        require(len(argv) == 1, "arguments", "one JSON path")
        return operation(argv[0], stream)
    except Exception as exc:

        def failed(reason=exc):
            raise reason

        return run_action("notes.load", failed, stream)
