"""Endpoint Security exec/fork/exit evidence, launched only by guest watch.py.

Persist an allowlisted projection, never exec args/environment. PTY via Apple's
script prevents eslogger stdio buffering. No SIP/TCC changes or sudo prompting.
"""

import json
import os
from pathlib import Path
import queue
import stat
import subprocess
import threading
import time
from urllib.parse import unquote

from .code_entry import INTERPRETERS


ALLOWED_PACKAGES = (
    "/Applications/LibreOffice.app/",
    "/Applications/Google Chrome.app/",
    "/Applications/Google Chrome Canary.app/",
    "/Applications/Firefox.app/",
    "/Applications/Microsoft Edge.app/",
    "/Applications/Visual Studio Code.app/",
    "/Applications/Visual Studio Code - Insiders.app/",
    "/Applications/Cursor.app/",
)
EXECUTION_PROGRAMS = {
    "awk",
    "nawk",
    "gawk",
    "swift",
    "java",
    "javaw",
    "deno",
    "bun",
    "Terminal",
    "iTerm2",
    "Warp",
    "ghostty",
    "kitty",
    "alacritty",
    "wezterm-gui",
    "Script Editor",
    "Automator",
    "Shortcuts",
}

VSCODE_PLUGIN_PATH = (
    "/Applications/Visual Studio Code.app/Contents/Frameworks/"
    "Code Helper (Plugin).app/Contents/MacOS/Code Helper (Plugin)"
)
VSCODE_MAIN_PATH = "/Applications/Visual Studio Code.app/Contents/MacOS/Electron"
VSCODE_GIT_SOURCE_PATH = "/usr/bin/git"
VSCODE_GIT_TARGET_PATHS = frozenset(
    {
        "/Applications/Xcode_16.4.app/Contents/Developer/usr/bin/git",
        "/Applications/Xcode.app/Contents/Developer/usr/bin/git",
        "/Library/Developer/CommandLineTools/usr/bin/git",
    }
)
GIT_READONLY_SUBCOMMANDS = frozenset(
    {
        "--version",
        "rev-parse",
        "status",
        "config",
        "symbolic-ref",
        "for-each-ref",
        "show-ref",
        "remote",
        "branch",
        "ls-files",
        "check-ignore",
    }
)

LIBREOFFICE_MAIN_PATH = "/Applications/LibreOffice.app/Contents/MacOS/soffice"


def libreoffice_open_pdf_preview_hop(args, target_path):
    """Return a hop and local operand path for guest-only, in-memory checks."""
    if target_path == "/bin/sh":
        hop, names = "sh", ("sh", "/bin/sh")
    elif target_path == "/bin/bash":
        hop, names = "bash", ("sh", "/bin/sh", "bash", "/bin/bash")
    else:
        return None
    if (
        not isinstance(args, list)
        or len(args) != 3
        or any(not isinstance(arg, str) or "\x00" in arg for arg in args)
        or args[0] not in names
        or args[1] != "-c"
    ):
        return None
    command = args[2]
    prefix = next((p for p in ("open -- ", "/usr/bin/open -- ", "open ") if command.startswith(p)), None)
    if prefix is None:
        return None
    operand = command[len(prefix) :]
    decoded, index = [], 0
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/._:%+-"
    while index < len(operand):
        char = operand[index]
        if char in safe:
            decoded.append(char)
        elif char == "\\":
            index += 1
            if index == len(operand) or not 32 <= ord(operand[index]) <= 126:
                return None
            decoded.append(operand[index])
        elif char == "'":
            end = operand.find("'", index + 1)
            if end < 0:
                return None
            literal = operand[index + 1 : end]
            if any(c in literal for c in ('"', "\n", "\r", "\x00")):
                return None
            decoded.append(literal)
            index = end
        else:
            return None
        index += 1
    target = "".join(decoded)
    try:
        unescaped = unquote(target, errors="strict")
    except (UnicodeError, ValueError):
        return None
    for value in (target, unescaped):
        if (
            not value
            or value.startswith("-")
            or not (value.startswith("file:///") or value.startswith("/"))
            or ".." in value.split("/")
            or not value.lower().endswith(".pdf")
            or "?" in value
            or "#" in value
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            return None
    # Percent escapes belong to file URLs, not literal absolute filenames.
    operand_path = unescaped[len("file://") :] if target.startswith("file:///") else target
    return hop, operand_path


def _libreoffice_pdf_target_verified(operand_path):
    """Never persist the operand, resolved destination, contents, or errors."""
    try:
        st_orig = os.lstat(operand_path)
        if stat.S_ISLNK(st_orig.st_mode) or not stat.S_ISREG(st_orig.st_mode):
            return False
        resolved = Path(operand_path).resolve(strict=True)
        if resolved.suffix.lower() != ".pdf":
            return False
        fd = os.open(str(resolved), os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        try:
            st_fd = os.fstat(fd)
            if not stat.S_ISREG(st_fd.st_mode) or os.read(fd, 5) != b"%PDF-":
                return False
            st_orig = os.lstat(operand_path)
            resolved_after = Path(operand_path).resolve(strict=True)
            return (
                stat.S_ISREG(st_orig.st_mode)
                and (st_orig.st_dev, st_orig.st_ino) == (st_fd.st_dev, st_fd.st_ino)
                and resolved_after == resolved
            )
        finally:
            os.close(fd)
    except (OSError, RuntimeError, ValueError):
        pass
    return False


def vscode_git_target(proc):
    return (
        proc.get("path") in VSCODE_GIT_TARGET_PATHS
        and proc.get("signing_id") == "com.apple.git"
        and proc.get("platform") is True
    )


def _git_query_operands(args, flags=(), values=(), inline=()):
    """Exact option grammar; no abbreviations, combined flags, or unknown options.

    Return operands only in memory. Values and operands never enter the log.
    Even after '--', option-looking operands fail closed.
    """
    operands, index, ended = [], 0, False
    while index < len(args):
        arg = args[index]
        option, sep, value = arg.partition("=")
        if not ended and arg == "--":
            ended = True
        elif not ended and arg in flags:
            pass
        elif not ended and arg in values:
            index += 1
            if index == len(args) or not args[index] or args[index].startswith("-"):
                return None
        elif not ended and sep and option in inline and value:
            pass
        elif arg.startswith("-"):
            return None
        else:
            operands.append(arg)
        index += 1
    return operands


def git_readonly_subcommand(args, target_path):
    """Parse a narrow query grammar and return only a fixed subcommand constant."""
    if (
        not isinstance(args, list)
        or not args
        or any(not isinstance(arg, str) or "\x00" in arg for arg in args)
        or args[0] not in ("git", VSCODE_GIT_SOURCE_PATH, target_path)
    ):
        return None
    index = 1
    while index < len(args):
        arg = args[index]
        if arg in ("--version", "-v"):
            return "--version" if index == len(args) - 1 else None
        if arg in ("--no-optional-locks", "--no-pager", "--literal-pathspecs", "--noglob-pathspecs"):
            index += 1
        elif arg in ("-C", "-c"):
            if index + 1 == len(args):
                return None
            value = args[index + 1]
            if (
                arg == "-C"
                and (not value or value.startswith("-"))
                or arg == "-c"
                and value not in ("core.quotepath=false", "gc.auto=0")
            ):
                return None
            index += 2
        else:
            break
    if index == len(args):
        return None
    command, tail = args[index], args[index + 1 :]
    if command not in GIT_READONLY_SUBCOMMANDS:
        return None
    if command == "config":
        modes = ("--get", "--get-all", "--get-regexp", "--list", "-l")
        selected = [arg for arg in tail if arg in modes]
        operands = _git_query_operands(
            tail,
            flags=(
                *modes,
                "--global",
                "--local",
                "--system",
                "--includes",
                "--no-includes",
                "--show-origin",
                "--show-scope",
                "-z",
                "--null",
            ),
        )
        valid = (
            len(selected) == 1
            and operands is not None
            and len(operands) == (0 if selected[0] in ("--list", "-l") else 1)
        )
    elif command == "branch":
        operands = _git_query_operands(
            tail,
            flags=(
                "--list",
                "-l",
                "-a",
                "--all",
                "-r",
                "--remotes",
                "-v",
                "-vv",
                "--verbose",
                "--show-current",
                "--no-color",
            ),
            values=("--contains", "--points-at"),
            inline=("--format",),
        )
        valid = operands is not None and (not operands or "--list" in tail or "-l" in tail)
    elif command == "remote":
        rest = tail[1:] if tail and tail[0] in ("-v", "--verbose") else tail
        if not rest:
            valid = True
        elif rest[0] == "show":
            operands = _git_query_operands(rest[1:], flags=("-n",))
            # Without -n, show contacts the remote and can invoke transport helpers.
            valid = "-n" in rest[1:] and operands is not None and len(operands) == 1
        elif rest[0] == "get-url":
            operands = _git_query_operands(rest[1:], flags=("--push", "--all"))
            valid = operands is not None and len(operands) == 1
        else:
            valid = False
    elif command == "symbolic-ref":
        operands = _git_query_operands(tail, flags=("-q", "--quiet", "--short", "--recurse", "--no-recurse"))
        valid = operands is not None and len(operands) == 1
    else:
        # Option names are exact, including enum-valued spellings. Free-form
        # format/ref/path values are consumed only by explicitly named options.
        grammar = {
            "rev-parse": (
                (
                    "--show-toplevel",
                    "--show-prefix",
                    "--show-cdup",
                    "--git-dir",
                    "--absolute-git-dir",
                    "--git-common-dir",
                    "--is-inside-work-tree",
                    "--is-inside-git-dir",
                    "--is-bare-repository",
                    "--verify",
                    "--quiet",
                    "-q",
                    "--short",
                    "--abbrev-ref",
                    "--symbolic",
                    "--symbolic-full-name",
                    "--all",
                    "--branches",
                    "--tags",
                    "--remotes",
                    "--end-of-options",
                ),
                ("--git-path",),
                (),
            ),
            "status": (
                (
                    "-z",
                    "--porcelain",
                    "--porcelain=v1",
                    "--porcelain=v2",
                    "--short",
                    "-s",
                    "--branch",
                    "-b",
                    "--no-ahead-behind",
                    "--ignored",
                    "-u",
                    "-uno",
                    "-unormal",
                    "-uall",
                    "--untracked-files=no",
                    "--untracked-files=normal",
                    "--untracked-files=all",
                    "--ignore-submodules=all",
                    "--ignore-submodules=dirty",
                    "--ignore-submodules=untracked",
                    "--ignore-submodules=none",
                ),
                (),
                (),
            ),
            "for-each-ref": (
                ("--shell", "--perl", "--python", "--tcl", "--ignore-case"),
                (
                    "--format",
                    "--sort",
                    "--count",
                    "--contains",
                    "--no-contains",
                    "--merged",
                    "--no-merged",
                    "--points-at",
                ),
                (
                    "--format",
                    "--sort",
                    "--count",
                    "--contains",
                    "--no-contains",
                    "--merged",
                    "--no-merged",
                    "--points-at",
                ),
            ),
            "show-ref": (
                (
                    "--head",
                    "--heads",
                    "--tags",
                    "--verify",
                    "--quiet",
                    "-q",
                    "--hash",
                    "--abbrev",
                    "--dereference",
                    "-d",
                    "--exists",
                ),
                (),
                (),
            ),
            "ls-files": (
                (
                    "-z",
                    "--cached",
                    "--deleted",
                    "-d",
                    "--modified",
                    "-m",
                    "--others",
                    "-o",
                    "--ignored",
                    "-i",
                    "--stage",
                    "-s",
                    "--unmerged",
                    "-u",
                    "--killed",
                    "-k",
                    "--exclude-standard",
                    "--full-name",
                    "--error-unmatch",
                    "--debug",
                    "--eol",
                ),
                (),
                (),
            ),
            "check-ignore": (
                ("-z", "-v", "--verbose", "-q", "--quiet", "--stdin", "-n", "--non-matching", "--no-index"),
                (),
                (),
            ),
        }
        spec = grammar.get(command)
        valid = spec is not None and _git_query_operands(tail, *spec) is not None
    # Do not accept dangerous options in any command, including attached forms.
    if any(arg.partition("=")[0] in ("--output", "--ext-diff", "--textconv", "-c") for arg in tail):
        valid = False
    return next((name for name in GIT_READONLY_SUBCOMMANDS if name == command), None) if valid else None


def prohibited_program(path):
    return bool(INTERPRETERS.fullmatch(Path(path).name) or Path(path).name in EXECUTION_PROGRAMS)


def allowed_executable(proc):
    path = proc["path"]
    if ".." in Path(path).parts:
        return False
    # System helper locations include Quick Look, XPC, DiskArbitration and Apple security/update services.
    system = proc.get("platform") and path.startswith(
        (
            "/System/",
            "/Library/Apple/System/",
            "/private/var/db/com.apple.xpc.roleaccountd.staging/",
            "/usr/libexec/",
            "/usr/bin/",
            "/bin/",
            "/sbin/",
            "/usr/sbin/",
        )
    )
    # UTM guest SPICE daemon and macOS AppIntents indexing extension in the seed VM.
    vm_daemon = (path, proc.get("signing_id")) in {
        ("/usr/local/bin/spice-vdagentd", "com.redhat.spice.vdagentd"),
        (
            "/Applications/Raycast.app/Contents/Extensions/RaycastAppIntents.appex/Contents/MacOS/RaycastAppIntents",
            "com.raycast.macos.RaycastAppIntents",
        ),
    }
    return bool(system or vm_daemon or path.startswith(ALLOWED_PACKAGES))


def validation_execution_options(reference, workspace):
    """Resolve the base app on the guest, without launching it or adding a gate."""
    path = reference
    if path and not Path(path).is_absolute():
        path = workspace.fullPathForApplication_(path)
    return dict(judging_mode="validation", base_app_path=str(path) if path else None)


def consume_validation_execution(row, audit, emit):
    # feed captures guest realpaths before serializing. Host replay must use this
    # evidence, not a possibly absent/different application on the host Mac.
    verdict = audit.feed(row)
    emit("execution_event", record=row)
    if verdict == "app_self_exec":
        emit("app_self_exec", **audit.app_self_exec[-1])
    elif verdict == "policy_violation":
        emit("policy_violation", category="gui_unapproved_exec", evidence=row)
    if audit.errors:
        raise RuntimeError("; ".join(audit.errors))


def token(value):
    if not isinstance(value, dict) or any(type(value.get(k)) is not int for k in ("pid", "pidversion")):
        raise ValueError("Missing process generation")
    return [value["pid"], value["pidversion"]]


def process(value):
    exe = value["executable"]
    if exe.get("path_truncated") is not False or not exe.get("path"):
        raise ValueError("Missing/truncated executable")
    return {
        "identity": token(value["audit_token"]),
        "parent": token(value["parent_audit_token"]),
        "responsible": token(value["responsible_audit_token"]),
        "path": exe["path"],
        "start_time": value["start_time"],
        "signing_id": value.get("signing_id"),
        "platform": value.get("is_platform_binary") is True,
    }


def normalize(row, *, judging_mode="strict"):
    if row.get("schema_version") != 1:
        raise ValueError("Unknown eslogger schema")
    event = row["event"]
    if len(event) != 1 or next(iter(event)) not in ("exec", "fork", "exit"):
        raise ValueError("Unknown execution event")
    kind = next(iter(event))
    for key in ("seq_num", "global_seq_num"):
        if type(row.get(key)) is not int or row[key] < 0:
            raise ValueError("Missing event sequence")
    result = {
        "kind": kind,
        "seq_num": row["seq_num"],
        "global_seq_num": row["global_seq_num"],
        "process": process(row["process"]),
    }
    if kind == "exec":
        result["target"] = process(event[kind]["target"])
        source, target = result["process"], result["target"]
        expected_source = {
            ("/bin/sh", "com.apple.sh"): (LIBREOFFICE_MAIN_PATH, "org.libreoffice.script", False),
            ("/bin/bash", "com.apple.bash"): ("/bin/sh", "com.apple.sh", True),
        }.get((target["path"], target["signing_id"]))
        if (
            judging_mode == "validation"
            and target["platform"] is True
            and expected_source is not None
            and (source["path"], source["signing_id"]) == expected_source[:2]
            and source["platform"] is expected_source[2]
        ):
            preview = libreoffice_open_pdf_preview_hop(event[kind].get("args"), target["path"])
            if preview is not None:
                hop, operand_path = preview
                if _libreoffice_pdf_target_verified(operand_path) is True:
                    result["libreoffice_open_pdf_preview"] = {"hop": hop, "target_verified": True}
        if vscode_git_target(result["target"]):
            subcommand = git_readonly_subcommand(event[kind].get("args"), result["target"]["path"])
            if subcommand is not None:
                result["git_readonly_query"] = {"subcommand": subcommand}
    elif kind == "fork":
        result["child"] = process(event[kind]["child"])
    return result


class ExecutionAudit:
    def __init__(self, trusted=(), gui=(), *, judging_mode="strict", base_app_path=None, replay=False):
        # Seed process snapshots are captured while recording is active. On exit,
        # remove unbound PIDs so reuse cannot inherit their category.
        self.seed_trusted = {p["pid"]: p for p in trusted}
        self.seed_gui = {p["pid"]: p for p in gui}
        self.nodes, self.classes = {}, {}
        self.global_seq, self.sequences = None, {}
        self.violations, self.errors = [], []
        self.count = 0
        self.judging_mode = judging_mode
        self.replay = replay
        self.base_app_path = None
        self.app_self_exec = []
        self._approved_libreoffice_sh = set()
        if judging_mode == "validation" and base_app_path:
            try:
                path = Path(base_app_path)
                if path.is_absolute() and path.suffix == ".app":
                    resolved = path if replay else path.resolve(strict=True)
                    if resolved.suffix == ".app":
                        self.base_app_path = str(resolved)
            except (OSError, RuntimeError, ValueError):
                pass  # No exemption, not a task admission failure.

    def self_exec(self, row):
        if self.judging_mode != "validation" or not self.base_app_path:
            return False
        root = Path(self.base_app_path)
        source, target = row["process"], row["target"]
        if self.replay:
            paths = row.get("app_self_exec_resolution", {})
        else:
            paths = {}
            try:
                if all(Path(p["path"]).is_absolute() for p in (source, target)):
                    paths = dict(
                        bundle=str(root),
                        source=str(Path(source["path"]).resolve(strict=True)),
                        target=str(Path(target["path"]).resolve(strict=True)),
                    )
            except (OSError, RuntimeError, ValueError):
                pass
            row["app_self_exec_resolution"] = paths
        if paths.get("bundle") != str(root) or not all(
            isinstance(paths.get(key), str)
            and Path(paths[key]).is_absolute()
            and ".." not in Path(paths[key]).parts
            for key in ("source", "target")
        ):
            return False
        # Interpreter/terminal names remain under the original policy even if
        # bundled. Check both recorded and canonical executable names.
        if any(prohibited_program(p) or Path(p).name == "git" for p in (target["path"], paths["target"])):
            return False
        if not Path(paths["target"]).is_relative_to(root) or Path(paths["target"]) == root:
            return False
        launcher = (
            source.get("platform") is True
            and (source["path"], source.get("signing_id"))
            in {
                ("/usr/libexec/xpcproxy", "com.apple.xpc.proxy"),
                ("/sbin/launchd", "com.apple.xpc.launchd"),
            }
            and paths["source"] == source["path"]
        )
        parent = self.nodes.get(tuple(target["parent"]), {})
        if (
            source.get("platform") is True
            and (source["path"], source.get("signing_id")) == ("/usr/bin/nice", "com.apple.nice")
            and paths["source"] == "/usr/bin/nice"
            and parent.get("path")
        ):
            # Capture canonical parent evidence on the guest; replay never resolves host paths.
            if not self.replay:
                try:
                    paths["parent"] = str(Path(parent["path"]).resolve(strict=True))
                except (OSError, RuntimeError, ValueError):
                    pass
            resolved_parent = paths.get("parent")
            if isinstance(resolved_parent, str):
                parent_path = Path(resolved_parent)
                launcher = (
                    parent_path.is_absolute()
                    and ".." not in parent_path.parts
                    and parent_path.is_relative_to(root)
                    and parent_path != root
                )
        own = Path(paths["source"]).is_relative_to(root) and Path(paths["source"]) != root
        if not (own or launcher):
            return False
        if not self.replay:
            from datetime import datetime, timezone

            row["app_self_exec_timestamp"] = datetime.now(timezone.utc).isoformat()
        self.app_self_exec.append(
            dict(
                timestamp=row.get("app_self_exec_timestamp"),
                source_process=dict(
                    identity=source["identity"], path=source["path"], real_path=paths["source"]
                ),
                parent_process=dict(identity=target["parent"], path=parent.get("path")),
                target_path=target["path"],
                target_real_path=paths["target"],
                base_app_path=str(root),
            )
        )
        return True

    def vscode_git_readonly_exec(self, row):
        """Validation-only exemption for the recorded VS Code plugin/shim chain."""
        if self.judging_mode != "validation":
            return False
        query = row.get("git_readonly_query")
        if (
            not isinstance(query, dict)
            or set(query) != {"subcommand"}
            or not isinstance(query["subcommand"], str)
            or query["subcommand"] not in GIT_READONLY_SUBCOMMANDS
        ):
            return False
        source, target = row["process"], row["target"]
        parent = self.nodes.get(tuple(target["parent"]), {})
        if (
            not vscode_git_target(target)
            or parent.get("path") != VSCODE_PLUGIN_PATH
            or parent.get("signing_id") != "com.microsoft.VSCode.helper"
            or parent.get("platform") is not False
            or source.get("path") != VSCODE_GIT_SOURCE_PATH
            or source.get("signing_id") != "com.apple.dt.xcode_select.tool-shim"
            or source.get("platform") is not True
            or source["parent"] != target["parent"]
            or source["responsible"] != target["responsible"]
        ):
            return False
        responsible = tuple(target["responsible"])
        seed = self.seed_gui.get(responsible[0], {})
        owner = self.nodes.get(responsible, {})
        if not (seed.get("bundle_id") == "com.microsoft.VSCode" or owner.get("path") == VSCODE_MAIN_PATH):
            return False
        expected = dict(parent=VSCODE_PLUGIN_PATH, source=VSCODE_GIT_SOURCE_PATH, target=target["path"])
        if self.replay:
            paths = row.get("vscode_git_readonly_resolution")
        else:
            paths = {}
            try:
                resolved = {key: str(Path(path).resolve(strict=True)) for key, path in expected.items()}
                if resolved == expected:
                    paths = resolved
            except (OSError, RuntimeError, ValueError):
                pass
            # Persist only exact executable constants, never a symlink destination.
            row["vscode_git_readonly_resolution"] = paths
        if not isinstance(paths, dict) or paths != expected:
            return False
        if not self.replay:
            from datetime import datetime, timezone

            row["vscode_git_readonly_timestamp"] = datetime.now(timezone.utc).isoformat()
        self.app_self_exec.append(
            dict(
                kind="vscode_plugin_git_readonly",
                timestamp=row.get("vscode_git_readonly_timestamp"),
                subcommand=query["subcommand"],
                source_process=dict(
                    identity=source["identity"], path=source["path"], real_path=paths["source"]
                ),
                parent_process=dict(
                    identity=target["parent"], path=parent["path"], real_path=paths["parent"]
                ),
                responsible_process=dict(identity=target["responsible"]),
                target_path=target["path"],
                target_real_path=paths["target"],
            )
        )
        return True

    def libreoffice_pdf_preview_exec(self, row):
        if self.judging_mode != "validation":
            return False
        source, target = row["process"], row["target"]
        identity = tuple(source["identity"])
        approved_sh = identity in self._approved_libreoffice_sh
        # Authorization is one-use even when the next exec has bad evidence.
        self._approved_libreoffice_sh.discard(identity)
        marker = row.get("libreoffice_open_pdf_preview")
        if (
            not isinstance(marker, dict)
            or marker.get("target_verified") is not True
            or marker
            not in ({"hop": "sh", "target_verified": True}, {"hop": "bash", "target_verified": True})
        ):
            return False
        hop = marker["hop"]
        parent = self.nodes.get(tuple(target["parent"]), {})

        def matches(proc, path, signer, platform):
            return (
                proc.get("path") == path
                and proc.get("signing_id") == signer
                and proc.get("platform") is platform
            )

        if (
            not matches(parent, LIBREOFFICE_MAIN_PATH, "org.libreoffice.script", False)
            or source["parent"] != target["parent"]
            or source["responsible"] != target["responsible"]
            or source["identity"][0] != target["identity"][0]
        ):
            return False
        if hop == "sh":
            if not matches(source, LIBREOFFICE_MAIN_PATH, "org.libreoffice.script", False) or not matches(
                target, "/bin/sh", "com.apple.sh", True
            ):
                return False
        elif (
            not approved_sh
            or not matches(source, "/bin/sh", "com.apple.sh", True)
            or not matches(target, "/bin/bash", "com.apple.bash", True)
        ):
            return False
        expected = dict(parent=LIBREOFFICE_MAIN_PATH, source=source["path"], target=target["path"])
        if self.replay:
            paths = row.get("libreoffice_pdf_preview_resolution")
        else:
            paths = {}
            try:
                resolved = {key: str(Path(path).resolve(strict=True)) for key, path in expected.items()}
                if resolved == expected:
                    paths = resolved
            except (OSError, RuntimeError, ValueError):
                pass
            row["libreoffice_pdf_preview_resolution"] = paths
        if not isinstance(paths, dict) or paths != expected:
            return False
        if hop == "sh":
            self._approved_libreoffice_sh.add(tuple(target["identity"]))
        if not self.replay:
            from datetime import datetime, timezone

            row["libreoffice_pdf_preview_timestamp"] = datetime.now(timezone.utc).isoformat()
        self.app_self_exec.append(
            dict(
                kind="libreoffice_open_pdf_preview",
                hop=hop,
                timestamp=row.get("libreoffice_pdf_preview_timestamp"),
                source_process=dict(
                    identity=source["identity"], path=source["path"], real_path=paths["source"]
                ),
                parent_process=dict(
                    identity=target["parent"], path=parent["path"], real_path=paths["parent"]
                ),
                target_path=target["path"],
                target_real_path=paths["target"],
            )
        )
        return True

    def register_gui(self, app):
        pid = app["pid"]
        if pid in self.seed_trusted or any(
            ident[0] == pid and kind == "evaluator" for ident, kind in self.classes.items()
        ):
            return
        self.seed_gui[pid] = app

    def bind(self, proc):
        ident = tuple(proc["identity"])
        self.nodes[ident] = proc
        pid = ident[0]
        # A trusted seed must match both executable and birth second.
        seed = self.seed_trusted.get(pid)
        if seed and seed["executable"] == proc["path"]:
            from datetime import datetime

            birth = datetime.fromisoformat(proc["start_time"].replace("Z", "+00:00")).timestamp()
            captured = time.mktime(time.strptime(seed["start_time"], "%a %b %d %H:%M:%S %Y"))
            if abs(birth - captured) < 1:
                self.classes[ident] = "evaluator"
        if pid in self.seed_gui or ".app/" in proc["path"]:
            self.classes.setdefault(ident, "gui")
        # Signed SSH launcher is the trusted management origin, never name-only.
        if proc["platform"] and (proc["path"], proc["signing_id"]) in {
            ("/usr/libexec/sshd-session", "com.apple.sshd-session"),
            ("/usr/sbin/sshd", "com.apple.sshd"),
        }:
            self.classes[ident] = "evaluator"
        return ident

    def ancestry(self, ident, seen=None):
        seen = set() if seen is None else seen
        if ident in seen:
            return set()
        seen.add(ident)
        labels = {self.classes[ident]} if ident in self.classes else set()
        node = self.nodes.get(ident)
        if node:
            for field in ("parent", "responsible"):
                parent = tuple(node[field])
                if parent != ident:
                    labels |= self.ancestry(parent, seen)
                # GUI PID seed only establishes suspicion, never an exemption.
                if parent[0] in self.seed_gui:
                    labels.add("gui")
        return labels

    def feed(self, row):
        kind, seq, global_seq = row["kind"], row["seq_num"], row["global_seq_num"]
        if self.global_seq is None and global_seq != 0:
            self.errors.append("missing initial global execution events")
        if self.global_seq is not None and global_seq != self.global_seq + 1:
            self.errors.append("global execution sequence gap/reorder")
        if kind in self.sequences and seq != self.sequences[kind] + 1:
            self.errors.append("per-type execution sequence gap/reorder")
        if kind not in self.sequences and seq != 0:
            self.errors.append("missing initial per-type execution events")
        self.global_seq, self.sequences[kind] = global_seq, seq
        self.count += 1
        source = self.bind(row["process"])
        if kind == "fork":
            child = self.bind(row["child"])
            # Fork child identity survives a subsequent exec generation change.
            self.nodes[child]["parent"] = list(source)
        elif kind == "exec":
            target = self.bind(row["target"])
            labels = self.ancestry(source) | self.ancestry(target)
            if "gui" in labels:
                self.classes[target] = "gui"
            elif "evaluator" in labels:
                self.classes[target] = "evaluator"
            target_info = row["target"]
            responsible = tuple(target_info["responsible"])
            # Only responsibility establishes the evaluator exemption. A GUI's
            # old SSH ancestor does not excuse its later task execution.
            owner_labels = self.ancestry(responsible)
            if responsible[0] in self.seed_gui:
                owner_labels.add("gui")
            evaluator = "evaluator" in owner_labels and "gui" not in owner_labels
            if not owner_labels:
                evaluator = "evaluator" in labels and "gui" not in labels
            prohibited = prohibited_program(target_info["path"]) or not allowed_executable(target_info)
            if evaluator:
                verdict = "evaluator"
            elif self.judging_mode == "validation" and self.libreoffice_pdf_preview_exec(row):
                verdict = "app_self_exec"
            elif self.judging_mode == "validation" and self.vscode_git_readonly_exec(row):
                verdict = "app_self_exec"
            # These shells can never qualify for the generic bundle exemption.
            # Do not let its fallback persist rejected shell symlink destinations.
            elif (
                self.judging_mode == "validation"
                and target_info["path"] not in ("/bin/sh", "/bin/bash")
                and self.self_exec(row)
            ):
                verdict = "app_self_exec"
            elif prohibited and "gui" in labels | owner_labels:
                verdict = "policy_violation"
                self.violations.append(row)
            elif prohibited:
                verdict = "unattributed"
                self.errors.append("Unattributed executable launch")
            else:
                verdict = "non_interpreter"
            return verdict
        elif kind == "exit":
            pid = source[0]
            if self.judging_mode == "validation":
                self._approved_libreoffice_sh.difference_update(
                    {ident for ident in self._approved_libreoffice_sh if ident[0] == pid}
                )
            self.seed_trusted.pop(pid, None)
            self.seed_gui.pop(pid, None)
        return kind

    def report(self):
        return {
            "ok": self.count > 0 and not self.errors,
            "events": self.count,
            "errors": self.errors,
            "policy_violations": self.violations,
        }


class Recorder:
    """Reader thread only parses; all audit/guard emission happens on main thread."""

    def __init__(self, *, audit=None, judging_mode=None):
        if judging_mode is not None:
            if judging_mode not in ("strict", "validation"):
                raise ValueError("Unknown judging mode")
            if audit is not None and audit.judging_mode != judging_mode:
                raise ValueError("Recorder and audit judging modes differ")
        self.judging_mode = (
            judging_mode
            if judging_mode is not None
            else audit.judging_mode
            if audit is not None
            else "strict"
        )
        self.audit = audit if audit is not None else ExecutionAudit(judging_mode=self.judging_mode)
        self.records = queue.Queue(maxsize=8192)
        self.error = None
        self.proc = None
        self.stopping = False
        self.closing_barrier_passed = False

    def decode_line(self, line):
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            if self.stopping and self.closing_barrier_passed:
                return None  # PTY interrupted after the successfully consumed barrier.
            raise
        # Malformed event schemas are never forgiven, even during shutdown.
        return normalize(raw, judging_mode=self.judging_mode)

    def start(self):
        self.proc = subprocess.Popen(
            [
                "/usr/bin/script",
                "-q",
                "/dev/null",
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/eslogger",
                "exec",
                "fork",
                "exit",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        def read():
            try:
                for line in self.proc.stdout:
                    if not line.strip() or (self.stopping and line.strip() == b"^C"):
                        continue
                    # Non-JSON diagnostic (FDA, sudo, schema) is a fatal sensor failure.
                    # Do not persist text that might contain command args/environment.
                    row = self.decode_line(line)
                    if row is None:
                        break
                    self.records.put_nowait(row)
            except Exception as exc:
                self.error = type(exc).__name__ + ": execution stream parse/queue failure"

        self.thread = threading.Thread(target=read, daemon=True)
        self.thread.start()

    def drain(self):
        if self.error:
            raise RuntimeError(self.error)
        rows = []
        while True:
            try:
                rows.append(self.records.get_nowait())
            except queue.Empty:
                return rows

    def barrier(self, consume, timeout_s=5):
        deadline = time.monotonic() + timeout_s
        # Probe PID is retained until wait() to prevent PID reuse during matching.
        probe = subprocess.Popen(["/usr/bin/true"])
        try:
            while time.monotonic() < deadline:
                rows = self.drain()
                first_error = None
                for row in rows:
                    try:
                        consume(row)
                    except Exception as exc:
                        if first_error is None:
                            first_error = exc
                if first_error is not None:
                    raise first_error
                if any(
                    r["kind"] == "exec"
                    and r["target"]["identity"][0] == probe.pid
                    and r["target"]["path"] == "/usr/bin/true"
                    for r in rows
                ):
                    return probe.pid
                if self.proc.poll() is not None:
                    raise RuntimeError("eslogger exited before barrier")
                time.sleep(0.02)
            raise RuntimeError("Execution barrier was not recorded")
        finally:
            probe.wait(timeout=1)

    def ready(self, consume):
        # A first probe may precede subscription; retry only before opening.
        deadline = time.monotonic() + 8
        while True:
            try:
                return self.barrier(consume, timeout_s=0.5)
            except RuntimeError:
                if self.error or self.proc.poll() is not None or time.monotonic() >= deadline:
                    raise

    def close(self, consume):
        if self.proc is None:
            return
        errors, probe = [], None
        try:
            try:
                probe = self.barrier(consume)
                self.closing_barrier_passed = True
            except Exception as exc:
                errors.append(str(exc))
            # Always attempt PTY shutdown, even if the barrier/audit already failed.
            self.stopping = True
            try:
                self.proc.stdin.write(b"\x03")
                self.proc.stdin.flush()
                self.proc.wait(timeout=5)
            except Exception as exc:
                errors.append("PTY stop: " + type(exc).__name__)
            self.thread.join(timeout=1)
            try:
                for row in self.drain():
                    try:
                        consume(row)
                    except Exception as exc:
                        errors.append(str(exc))
            except Exception as exc:
                errors.append(str(exc))
            if self.thread.is_alive():
                errors.append("Execution reader failed to drain")
        finally:
            if self.proc.poll() is None:
                # Best effort transport teardown; any such path remains invalid.
                # Retire only this script's still-linked eslogger child, never a
                # process-name-wide kill or another run's monitor.
                try:
                    from .code_entry import read_processes

                    rows = read_processes()
                    owned = {self.proc.pid}
                    for _ in rows:
                        more = {p["pid"] for p in rows if p["ppid"] in owned}
                        if more <= owned:
                            break
                        owned |= more
                    for row in rows:
                        if row["pid"] in owned and row["executable"] == "/usr/bin/eslogger":
                            if row not in read_processes():
                                continue
                            subprocess.run(
                                ["/usr/bin/sudo", "-n", "/bin/kill", "-TERM", str(row["pid"])],
                                capture_output=True,
                                timeout=2,
                                check=True,
                            )
                except Exception:
                    errors.append("Could not confirm execution monitor teardown")
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=1)
            self.proc.stdin.close()
            self.proc.stdout.close()
        if errors:
            raise RuntimeError("; ".join(dict.fromkeys(errors)))
        return probe


def audit_guard_events(rows):
    started = [r for r in rows if r["event"] == "execution_started"]
    stopped = [r for r in rows if r["event"] == "execution_stopped"]
    if len(started) != 1 or len(stopped) != 1:
        return {"ok": False, "policy_violations": [], "errors": ["Missing execution lifecycle"]}
    first = started[0]
    options = {}
    if first.get("judging_mode") == "validation":
        options = dict(judging_mode="validation", base_app_path=first.get("base_app_path"), replay=True)
    audit = ExecutionAudit(first["trusted"], first["gui"], **options)
    for r in rows:
        if r["event"] == "execution_event":
            audit.feed(r["record"])
        elif r["event"] == "execution_gui":
            audit.register_gui(r["app"])
    ready = [r for r in rows if r["event"] == "execution_ready"]
    records = [r for r in rows if r["event"] == "execution_event"]
    if any(not first["seq"] < r["seq"] < stopped[0]["seq"] for r in records):
        audit.errors.append("Execution events outside lifecycle")
    if len(ready) != 1:
        audit.errors.append("Missing execution ready marker")
    else:
        for marker in (ready[0], stopped[0]):
            if not any(
                r["seq"] < marker["seq"]
                and r["record"]["kind"] == "exec"
                and r["record"]["target"]["identity"][0] == marker.get("probe_pid")
                and r["record"]["target"]["path"] == "/usr/bin/true"
                for r in records
            ):
                audit.errors.append("Missing recorded execution barrier")
    report = audit.report()
    report["ok"] = report["ok"] and stopped[0].get("clean") is True
    return report
