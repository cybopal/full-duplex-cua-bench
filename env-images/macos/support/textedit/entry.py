import sys
from pathlib import Path
from textedit.diagnostics import run_action
from common import read_json, ScriptRunner
from common.core import require
from textedit.actions import dispatch


def execute_file(path, stream=sys.stdout):
    holder = {}

    def load():
        data = read_json(path)
        require(
            set(data) == {"schema", "initial", "scope", "actions"}
            and type(data["schema"]) is int
            and data["schema"] == 1,
            "data.schema",
            "schema/initial/scope/actions",
        )
        require(
            isinstance(data["actions"], list) and all(isinstance(r, dict) for r in data["actions"]),
            "data.actions",
            "list of request objects",
        )
        holder["data"] = data
        return {"loaded": True}

    # Load success does not add an action line; malformed data uses the protocol.
    try:
        load()
    except Exception:
        return run_action("textedit.load", load, stream)
    runner = ScriptRunner(Path(path).resolve().parent)
    for req in holder["data"]["actions"]:
        rc = run_action(req.get("action", "textedit.invalid"), lambda: dispatch(req, runner), stream)
        if rc:
            return rc
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(
            run_action("textedit.load", lambda: require(False, "arguments", "one data.json path"), sys.stdout)
        )
    sys.exit(execute_file(sys.argv[1]))
