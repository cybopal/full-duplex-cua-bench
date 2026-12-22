"""Guest-only direct file launch and independent disk text read. No preferences."""

import sys
from pathlib import Path
from common.core import require, read_json, dumps
from common.executor import GUEST_PYTHON
from textedit.diagnostics import failure
from textedit.actions import safe_path, read_path
from common.normalize import line_endings


def disk_documents(paths):
    result = []
    for value in paths:
        safe_path(value)
        read_path(value)
        path = Path(value)
        require(path.is_file(), "disk.file", "existing task file", code="VERIFY_MISMATCH")
        raw = path.read_bytes()
        if path.suffix.lower() == ".rtf":
            from Foundation import NSData, NSAttributedString

            data = NSData.dataWithBytes_length_(raw, len(raw))
            attributed, _ = NSAttributedString.alloc().initWithRTF_documentAttributes_(data, None)
            require(attributed is not None, "disk.rtf", "readable RTF", code="VERIFY_MISMATCH")
            text = str(attributed.string())
        else:
            text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        result.append({"path": value, "text": line_endings(text)})
    return result


def execute(p):
    # Protect the host desktop / unrelated session when invoked directly.
    require(
        Path.home() == Path("/Users/admin")
        and Path(sys.executable).resolve() == Path(GUEST_PYTHON).resolve(),
        "setup.guest",
        "guest interpreter",
        code="SCOPE_VIOLATION",
    )
    require(set(p) == {"op", "paths"} and p["op"] in ("launch_files", "disk"), "setup.params", "op/paths")
    require(isinstance(p["paths"], list) and bool(p["paths"]), "setup.paths", "nonempty task paths")
    disk = disk_documents(p["paths"])
    if p["op"] == "launch_files":
        from AppKit import NSWorkspace

        # LaunchServices receives a document in the FIRST launch request.
        # No launchApplication, activate, JXA proxy or blank app launch precedes it.
        require(
            bool(NSWorkspace.sharedWorkspace().openFile_withApplication_(p["paths"][0], "TextEdit")),
            "setup.open_file",
            "file open accepted",
            code="VERIFY_MISMATCH",
        )
    return {"disk": disk}


if __name__ == "__main__":
    try:
        print(dumps({"ok": True, "result": execute(read_json(sys.argv[1]))}))
    except Exception as exc:
        print(dumps(failure(exc)))
