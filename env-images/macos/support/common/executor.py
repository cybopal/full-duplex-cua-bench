"""No shell, no retries; each child has a hard deadline and is killed by its own PID."""

from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
import tempfile
from importlib import resources
from .core import ActionError, dumps, loads, require, timeout_value, write_json

GUEST_PYTHON = "/opt/homebrew/Caskroom/miniconda/base/envs/server/bin/python3"


@dataclass
class Completed:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


class ProcessExecutor:
    def run(self, argv, timeout):
        timeout = timeout_value(timeout)
        # Prevent this guest-only primitive from touching the host desktop.
        require(
            Path(sys.executable).resolve() == Path(GUEST_PYTHON).resolve()
            and Path.home() == Path("/Users/admin"),
            "executor.guest",
            "guest GUEST_PYTHON",
            code="WRONG_ENVIRONMENT",
        )
        require(
            argv[0] in ("/usr/bin/osascript", GUEST_PYTHON), "executor.program", "guest script interpreter"
        )
        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
            )
        except OSError:
            raise ActionError("EXEC_FAILED", "spawn", "interpreter starts", "spawn failed") from None
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()  # Popen.kill targets only this PID; never kill an application by name.
            try:
                proc.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                proc.stdout.close()
                proc.stderr.close()
            raise ActionError(
                "TIMEOUT",
                "execute",
                {"timeout_s": timeout},
                "deadline exceeded",
                "Hard timeout; a dialog may be blocking; no retry",
            ) from None
        return Completed(proc.returncode, out, err)


class FakeExecutor:
    """Queue Completed/exception responses; record argv, code and decoded request, without launching."""

    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def run(self, argv, timeout):
        self.calls.append(
            dict(
                argv=list(argv),
                timeout=timeout,
                script=argv[-2] if "--worker" in argv else Path(argv[-2]).read_text(encoding="utf-8"),
                data=loads(Path(argv[-1]).read_text(encoding="utf-8")),
            )
        )
        if not self.responses:
            raise AssertionError("fake response queue exhausted")
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def reply(result):
    return Completed(stdout=dumps(dict(ok=True, result=result)))


class ScriptRunner:
    def __init__(self, work_dir, executor=None):
        self.work_dir = Path(work_dir)
        self.executor = executor if executor is not None else ProcessExecutor()

    def call(self, script, data, *, language="JavaScript", timeout_s=10):
        timeout_s = timeout_value(timeout_s)
        require(language in ("JavaScript", "AppleScript", "Python"), "script.language", "supported language")
        # Code is an explicit trusted library asset; task values never interpolate into it.
        script = Path(script).resolve()
        with tempfile.TemporaryDirectory(prefix="call-", dir=self.work_dir) as temp:
            path = Path(temp) / "data.json"
            write_json(path, data)
            package = script.parent.name
            if language == "Python":
                module = package + "." + script.stem
                argv = [GUEST_PYTHON, "-I", "-B", sys.argv[0], "--worker", module, str(path)]
                res = self.executor.run(argv, timeout_s)
            else:
                resource = resources.files(package).joinpath(script.name)
                with resources.as_file(resource) as source:
                    res = self.executor.run(
                        ["/usr/bin/osascript", "-l", language, str(source), str(path)], timeout_s
                    )
        if res.returncode:
            raise ActionError(
                "SCRIPT_FAILED",
                "execute",
                {"returncode": 0},
                {"returncode": res.returncode},
                "Script failed; see diag for diagnostics; a dialog may be blocking",
                diag={"stderr_tail": res.stderr},
            )
        try:
            require(
                len(res.stdout.strip().splitlines()) == 1, "parse", "one JSON line", code="INVALID_OUTPUT"
            )
            obj = loads(res.stdout)
            require(
                isinstance(obj, dict) and type(obj.get("ok")) is bool,
                "parse",
                "ok boolean",
                code="INVALID_OUTPUT",
            )
            if not obj["ok"]:
                err = obj.get("error", {})
                # Semantic codes/steps stay controlled; diagnostics use a separate allowlist.
                known = {
                    "AMBIGUOUS",
                    "CONFLICT",
                    "NOT_FOUND",
                    "VERIFY_MISMATCH",
                    "AX_MISSING",
                    "AX_DISABLED",
                    "AX_FAILED",
                    "AX_READ_FAILED",
                    "AX_STATE_UNSTABLE",
                    "SCRIPT_FAILED",
                    "SCOPE_VIOLATION",
                }
                code = err.get("code") if isinstance(err, dict) else None
                require(code in known, "parse", "known script error", code="INVALID_OUTPUT")
                steps = {
                    "menu.locate",
                    "menu.submenu",
                    "menu.enabled",
                    "dialog.locate",
                    "dialog.button",
                    "dialog.enabled",
                    "ax.application",
                    "ax.frontmost",
                    "ax.attribute",
                    "ax.press",
                    "dialog.scope",
                    "dialog.absence",
                    "notes.account",
                    "notes.folder",
                    "notes.write",
                    "notes.read",
                }
                step = err.get("step") if err.get("step") in steps else "script"
                # Retain useful counts and AX return codes, never arbitrary script error text.
                expected = err.get("expected")
                actual = err.get("actual")
                if type(expected) not in (int, float, bool):
                    expected = "successful application operation"
                if type(actual) not in (int, float, bool):
                    actual = "script reported failure"
                raise ActionError(
                    code,
                    step,
                    expected,
                    actual,
                    "Script operation failed; a dialog may be blocking; no retry",
                    diag=obj.get("diag", err.get("diag")),
                )
            require(set(obj) == {"ok", "result"}, "parse", "ok,result", code="INVALID_OUTPUT")
            return obj["result"]
        except (ValueError, TypeError):
            raise ActionError(
                "INVALID_OUTPUT", "parse", "one valid JSON object", "malformed output"
            ) from None
