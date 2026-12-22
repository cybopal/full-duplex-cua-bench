"""One-line JSON protocol. Checks: scoring correctness and credential containment."""

import fnmatch
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time


def diagnostic_text(value, limit=200, *, tail=False):
    # Credential containment: filter whole lines BEFORE taking a prefix/tail.
    clean = "".join(
        line
        for line in value.splitlines(keepends=True)
        if not re.search(r"token|password|secret|auth", line, re.I)
    )
    return clean[-limit:] if tail else clean[:limit]


def sanitize_diag(diag):
    """allowlist only; never serialize arbitrary objects or output payloads."""
    if not isinstance(diag, dict):
        return None
    result = {}
    for key in ("message", "property", "command", "attribute", "exception", "location", "stderr_tail"):
        if isinstance(diag.get(key), str):
            result[key] = diagnostic_text(diag[key], tail=key == "stderr_tail")
    for key in ("number", "returncode"):
        if key in diag and (diag[key] is None or type(diag[key]) is int):
            result[key] = diag[key]
    if isinstance(diag.get("role_path"), list):
        result["role_path"] = [
            {
                key: diagnostic_text(node[key], 40 if key == "title" else 200)
                for key in ("role", "subrole", "title")
                if isinstance(node.get(key), str)
            }
            for node in diag["role_path"]
            if isinstance(node, dict)
        ]
    if isinstance(diag.get("unreadable"), list):
        result["unreadable"] = [
            sanitize_diag({k: row[k] for k in ("attribute", "returncode", "role_path") if k in row})
            for row in diag["unreadable"]
            if isinstance(row, dict)
        ]
    return result


def exception_diag(exc):
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    diag = dict(exception=type(exc).__name__, message=str(exc))
    if tb is not None:
        # No traceback formatter: do not load or include a source line.
        diag["location"] = f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}"
    return sanitize_diag(diag)


class ActionError(Exception):
    def __init__(self, code, step, expected=None, actual=None, message="Action failed", diag=None):
        super().__init__(message)
        self.detail = dict(code=code, step=step, expected=expected, actual=actual, message=message)
        safe_diag = sanitize_diag(diag)
        if safe_diag is not None:
            self.detail["diag"] = safe_diag


def require(condition, step, expected, actual=None, code="INVALID_ARGUMENT"):
    if not condition:
        raise ActionError(code, step, expected, actual)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def loads(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate JSON key")
            out[key] = value
        return out

    def bad_constant(_):
        raise ValueError("nonfinite JSON number")

    def finite_float(raw_number):
        value = float(raw_number)
        if not math.isfinite(value):
            raise ValueError("nonfinite JSON number")
        return value

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=bad_constant, parse_float=finite_float)


def data_path(path):
    p = Path(path).expanduser().resolve()
    forbidden = (".codex", "auth*.json", "token", "codex-home*", "codex_home*")
    require(
        not any(fnmatch.fnmatch(part.lower(), pat) for part in p.parts for pat in forbidden),
        "data.path",
        "non-credential JSON path",
        code="PATH_FORBIDDEN",
    )
    require(p.suffix == ".json", "data.path", "*.json")
    return p


def read_json(path):
    p = data_path(path)
    try:
        return loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise ActionError(
            "INVALID_JSON", "data.read", "readable UTF-8 JSON", "unavailable or malformed"
        ) from None


def write_json(path, value):
    p = data_path(path)
    raw = dumps(value) + "\n"
    # Caller owns this explicit destination. Never recursively remove any directory.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=p.parent, prefix=".setup-", suffix=".json", delete=False
        ) as f:
            tmp = Path(f.name)
            f.write(raw)
        os.replace(tmp, p)
    except OSError:
        raise ActionError("IO_ERROR", "data.write", "writable explicit destination", "write failed") from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def timeout_value(value):
    require(
        type(value) in (int, float) and math.isfinite(value) and 0 < value <= 120,
        "timeout",
        "finite seconds in (0,120]",
    )
    return float(value)


def verify_equal(expected, actual, step="verify"):
    # JSON comparison deliberately distinguishes true from 1, absent from null, list order and duplicates.
    if dumps(expected) != dumps(actual):
        raise ActionError(
            "VERIFY_MISMATCH",
            step,
            expected,
            actual,
            "Read-back after writing differs from the expected result",
        )
    return actual


def run_action(action, operation, stream):
    start = time.monotonic()
    valid = isinstance(action, str) and re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", action)
    safe_action = action if valid else "common.invalid"
    try:
        require(valid, "action", "app.snake_case")
        result = operation()
        dumps(result)
        row = dict(ok=True, action=safe_action, result=result)
        rc = 0
    except ActionError as exc:
        row = dict(ok=False, action=safe_action, error=exc.detail)
        rc = 1
    except Exception as exc:
        row = dict(
            ok=False,
            action=safe_action,
            error=dict(
                code="INTERNAL_ERROR",
                step="dispatch",
                expected="valid action result",
                actual="internal failure",
                message="Internal error; see diag for diagnostics",
                diag=exception_diag(exc),
            ),
        )
        rc = 1
    row["elapsed_ms"] = round((time.monotonic() - start) * 1000, 3)
    stream.write(dumps(row) + "\n")
    stream.flush()
    return rc
