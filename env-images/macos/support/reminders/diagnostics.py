"""application boundary: diagnostic context, using common credential filtering."""

import re
from common import core


def attach(exc):
    if isinstance(exc, core.ActionError):
        if "diag" not in exc.detail:
            exc.detail["diag"] = core.sanitize_diag(
                dict(core.exception_diag(exc), command=exc.detail["step"])
            )
        exc.detail["diag"] = core.sanitize_diag(exc.detail["diag"])
    return exc


def require(*args, **kwargs):
    try:
        return core.require(*args, **kwargs)
    except core.ActionError as exc:
        raise attach(exc)


def verify_equal(*args, **kwargs):
    try:
        return core.verify_equal(*args, **kwargs)
    except core.ActionError as exc:
        raise attach(exc)


def run_action(action, operation, stream):
    # Same public action-name validation, moved inside the diagnostic boundary.
    valid = isinstance(action, str) and re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", action)

    def diagnosed():
        try:
            require(valid, "action", "app.snake_case")
            return operation()
        except core.ActionError as exc:
            raise attach(exc)

    return core.run_action(action if valid else "common.invalid", diagnosed, stream)
