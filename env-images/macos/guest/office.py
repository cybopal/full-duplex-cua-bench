"""Start LibreOffice and query a running instance using installed read-only UNO macros."""

from importlib.resources import files
import json
import re
from pathlib import Path
import subprocess
import tempfile
import time
import uuid
from urllib.parse import unquote

from . import office_files

SOFFICE = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
EXTENSIONS = {"writer": ".odt", "calc": ".ods", "impress": ".odp"}


def profile():
    return Path.home() / "Library/Application Support/LibreOffice/4"


def running():
    listing = subprocess.run(
        ["/bin/ps", "-ax", "-o", "command="], check=True, text=True, capture_output=True, timeout=15
    )
    for line in listing.stdout.splitlines():
        if not line.startswith(SOFFICE) or "vnd.sun.star.script:" in line:
            continue
        if "-env:UserInstallation=" in line:
            raise ValueError("unexpected LibreOffice profile on a fresh guest")
        return True
    return False


def query(app, *, document=None, render=False, measure_range=None, timeout=60, evidence=False):
    """Only the service supplies macro code. Trial inputs remain JSON in a private temporary directory."""
    if app not in EXTENSIONS:
        raise ValueError("unsupported office component")
    if measure_range is not None and (
        app != "calc"
        or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}", measure_range)
    ):
        raise ValueError("invalid measurement range")
    script = "uno_snapshot.py" if document else "uno_" + app + ".py"
    if evidence:
        script = "uno_evidence.py"
    source = files("guest").joinpath(script).read_text(encoding="utf-8")
    directory = profile() / "user/Scripts/python"
    if directory.resolve() != directory:
        raise ValueError("redirected LibreOffice script directory")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "state.json"
        params = Path(tmp) / "settings.json"
        params.write_text(
            json.dumps(
                {
                    "SUFFIX": EXTENSIONS[app],
                    "DOCUMENT": document,
                    "RENDER_SLIDES": render,
                    "MEASURE_RANGE": measure_range,
                    "OUT_PATH": str(out),
                }
            )
        )
        macro = directory / ("duplex_" + uuid.uuid4().hex + ".py")
        source += f"\nwith open({str(params)!r}) as config:\n    globals().update(json.load(config))\n"
        with macro.open("x", encoding="utf-8") as stream:
            stream.write(source)
        try:
            command = "vnd.sun.star.script:" + macro.name + "$run?language=Python&location=user"
            deadline = time.monotonic() + timeout
            subprocess.run([SOFFICE, command], check=True, capture_output=True, timeout=timeout)
            while time.monotonic() < deadline:
                if out.is_file() and not out.is_symlink():
                    try:
                        response = json.loads(out.read_bytes())
                    except json.JSONDecodeError:
                        pass
                    else:
                        if response.get("error") or response.get("errors") or response.get("ok") is False:
                            raise RuntimeError(
                                "LibreOffice state unavailable: "
                                + str(response.get("error") or response.get("errors"))
                            )
                        return response
                time.sleep(0.2)
            raise TimeoutError("LibreOffice did not complete the state read")
        finally:
            macro.unlink(missing_ok=True)


def launch(app, document):
    if document.suffix.lower() != EXTENSIONS[app] or not document.is_file():
        raise ValueError("invalid trial document")
    subprocess.Popen(
        [SOFFICE, str(document)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 75
    while not (profile() / ".lock").exists() and time.monotonic() < deadline:
        time.sleep(0.5)
    time.sleep(2)
    while time.monotonic() < deadline:
        if running():
            try:
                state = query(app, timeout=25)
            except (subprocess.SubprocessError, TimeoutError, RuntimeError):
                pass
            else:
                if any(unquote(row["url"]) == "file://" + str(document) for row in state["documents"]):
                    if app == "impress":
                        return
                    from .office_ui import activate

                    instance = activate()
                    focused = query(app, document=str(document), evidence=True, timeout=25)
                    if focused.get("focused") and instance.isActive():
                        return
        time.sleep(0.5)
    raise TimeoutError("LibreOffice document not ready")


def preserve(app, state):
    """An ambiguous or missing export is an evidence error, never proof of a successful undo."""
    def key(row):
        if row.get("url"):
            return ("url", row["url"])
        if not row.get("runtime_uid"):
            raise ValueError("missing identity for untitled buffer")
        return ("uid", row["runtime_uid"])

    snapshots = query(app, evidence=True)["documents"] if running() else []
    exports = {key(row): row["full_document"] for row in snapshots}
    if len(exports) != len(snapshots):
        raise ValueError("duplicate Office buffer identity")
    for row in state.get("uno", {}).get("documents", []):
        row["full_document"] = exports[key(row)]
    for row in state.get("batch3", {}).get("documents", []):
        if not row.get("source_only") and key(row) not in exports:
            raise ValueError("open Office document missing from export")
    state["preservation_documents"] = snapshots


def collect(app, config):
    from .text_tiers import MACOS_RULES, name_equal

    active = running()
    uno = (
        query(app, render=bool(config.get("pdf_paths")), measure_range=config.get("measure_range"))
        if active
        else {"ok": True, "documents": []}
    )
    uno.update(lo_running=active, profiles_probed=[str(profile())] if active else [])
    requested = set(config.get("pdf_paths", []))
    for path in config.get("pdf_paths", []):
        target = Path(path)
        for entry in target.parent.iterdir():
            if (
                entry.is_file()
                and not entry.is_symlink()
                and name_equal(target.name, entry.name, rules=MACOS_RULES)
            ):
                requested.add(str(entry))
    data = office_files.collect(dict(config, pdf_paths=sorted(requested)))
    # A requested export can be absent before or after the trial. Preserve None for scoring.
    errors = [
        pdf["pdf_probe_error"] for pdf in data["pdfs"].values()
        if pdf is not None and pdf.get("pdf_probe_error")
    ]
    windows_error = data.pop("lo_presenting_windows_error")
    if windows_error:
        errors.append(windows_error)
    return dict(app=app, collect_ok=not errors, collect_errors=errors, uno=uno, **data)
