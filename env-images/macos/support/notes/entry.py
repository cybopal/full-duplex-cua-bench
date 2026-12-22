"""Guest entry, one line per action, stops at first failure. No sticky failure state."""

import sys
from pathlib import Path
from common.core import read_json, require
from common.executor import ScriptRunner
from notes.actions import dispatch
from notes.model import run_action, exact, cli_main


def main(path, stream=sys.stdout, runner=None):
    code = 0
    document = None

    def load():
        nonlocal document
        document = read_json(path)
        if "actions" in document:
            exact(document, ("schema", "account", "initial", "scope", "actions"))
            require(type(document["schema"]) is int and document["schema"] == 1, "schema", 1)
            require(
                type(document["actions"]) is list and bool(document["actions"]), "actions", "nonempty list"
            )
        return {"loaded": True}

    # Loading errors use the same public protocol; successful load has no extra row.
    try:
        load()
    except Exception as error:

        def failed(reason=error):
            raise reason

        return run_action("notes.load", failed, stream)
    runner = runner or ScriptRunner(Path(path).resolve().parent)
    requests = document["actions"] if "actions" in document else [document]
    for request in requests:
        action = request.get("action", "notes.invalid") if isinstance(request, dict) else "notes.invalid"
        code = run_action(action, lambda: dispatch(request, runner), stream)
        if code:
            break
    return code


if __name__ == "__main__":
    sys.exit(cli_main(main, sys.argv[1:], sys.stdout))
