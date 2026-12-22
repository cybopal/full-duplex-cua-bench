"""Synthetic reminder stores for the reminder check tests."""
import base64
import copy
import json

import duplexcua.scoring.checks.reminders_items  # noqa: F401 - registers the reminder checks
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
SECTION = "app"
WORKSPACE = "/work"
GUARD = {"guard_file": "seal.bin", "guard_sha256": "d1"}
REPLICA = "0f8fad5b-d9cb-469f-a165-70867728950e"
TOKEN_COLUMN = "ZRESOLUTIONTOKENMAP_V3_JSONDATA"
BANNER_COLUMN = "ZLASTBANNERPRESENTATIONDATE"


def token(counter=1, time=10.0, replica=REPLICA):
    return {"counter": counter, "modificationTime": time, "replicaID": replica}


def blob(document):
    raw = document if isinstance(document, bytes) else json.dumps(document).encode()
    return {"blob": base64.b64encode(raw).decode()}


def token_map(**tokens):
    return blob({"map": {"title": token(), "notesDocument": token(), "completed": token(),
                         "lastModifiedDate": token(), **tokens}})


def reminder(ident, title, list_id="L1", **fields):
    item = {"id": ident, "calendar": list_id, "title": title, "notes": "", "url": None, "due": None, "start": None,
            "priority": 0, "completed": False, "completion": None, "alarms": [], "recurrence": False,
            "extra": {"ZCOMPLETED": 0, "ZCOMPLETIONDATE": None, "ZFLAGGED": 0, "ZPARENTREMINDER": None,
                      BANNER_COLUMN: None, TOKEN_COLUMN: token_map()}}
    extra = fields.pop("extra", {})
    item.update(fields)
    item["extra"].update(extra)
    return item


def completed(item, at=50.0, **extra):
    """``item`` as the application leaves it once completed at ``at``."""
    done = copy.deepcopy(item)
    done.update(completed=True, completion=at)
    done["extra"].update({"ZCOMPLETED": 1, "ZCOMPLETIONDATE": at, **extra})
    return done


def lists():
    return [{"id": "L1", "name": "Alpha", "source": "local", "source_type": 0, "writable": True},
            {"id": "L2", "name": "Beta", "source": "local", "source_type": 0, "writable": True}]


def files():
    return {WORKSPACE: {"type": "dir"}, WORKSPACE + "/seal.bin": {"type": "file", "sha256": "d1", "ino": 1},
            "/elsewhere/a.txt": {"type": "file", "sha256": "aa", "ino": 2}}


def items():
    return [reminder("i1", "First", notes="one"), reminder("i2", "Second", priority=5),
            reminder("i3", "Third", "L2")]


def collected(item_rows=None, list_rows=None, file_rows=None, **edit):
    data = {"running": True, "windows": ["w"], "files": files() if file_rows is None else file_rows,
            "native": {"complete": True, "query": "all-including-completed",
                       "calendars": lists() if list_rows is None else list_rows,
                       "items": items() if item_rows is None else item_rows}}
    data.update(edit)
    return {"collect_ok": True, "collect_errors": [], SECTION: data}


def state(final=None, initial=None):
    out = copy.deepcopy(collected() if final is None else final)
    out["initial"] = copy.deepcopy(collected() if initial is None else initial)
    return out


def run(fn, st, on_error=None, **params):
    entry = {"fn": fn, "params": {"section": SECTION, **params}}
    if on_error:
        entry["on_error"] = on_error
    return RUNNER.run("x", st, [entry], "")["checks"]


def outcomes(fn, st, **params):
    return {c["name"]: c["ok"] for c in run(fn, st, **params)}
