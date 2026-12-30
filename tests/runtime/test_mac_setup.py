"""Offline validation of setup primitives using synthetic fixtures in a temporary home."""
import base64
import hashlib
from pathlib import Path
import runpy
import stat

import pytest


ROOT = Path(__file__).resolve().parents[2] / "env-images/macos/guest"


def test_file_round_trip_and_checksum(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(stat, "UF_IMMUTABLE", 2, raising=False)
    setup = runpy.run_path(str(ROOT / "setup.py"))
    finder = runpy.run_path(str(ROOT / "finder.py"))
    root = tmp_path.resolve() / "QA/workspace"
    data = b"example"
    digest = hashlib.sha256(data).hexdigest()
    plan = dict(app="finder", collect=dict(workspace=str(root)),
                setup=[dict(type="workspace", path=str(root)), dict(type="directory", path=str(root)),
                       dict(type="file", path=str(root / "example.txt"), sha256=digest,
                            data=base64.b64encode(data).decode())])
    setup["prepare"](plan)
    record = finder["collect"](plan["collect"])
    assert record["collect_ok"] and record["collect_errors"] == []
    assert record["files"]["example.txt"]["sha256"] == digest
    assert record["files"]["example.txt"]["ino"] == (root / "example.txt").stat().st_ino
    plan["setup"][-1]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        setup["prepare"](plan)


def test_setup_rejects_links_and_escaping_paths(tmp_path):
    child = runpy.run_path(str(ROOT / "setup.py"))["child"]
    root = tmp_path.resolve() / "root"
    root.mkdir()
    (root / "link").symlink_to(root.parent)
    for path in [root, root / "link" / "file", root / ".." / "file", root.parent, Path("relative")]:
        with pytest.raises(ValueError):
            child(path, [root])


def test_inspection_store_preserves_types_and_source_bytes(tmp_path):
    import sqlite3

    store = runpy.run_path(str(ROOT / "inspection/store.py"))
    path = tmp_path.resolve() / "fixture.sqlite"
    db = sqlite3.connect(path)
    try:
        db.execute("create table objects (integer_value, real_value, missing_value, text_value, binary_value)")
        db.execute("insert into objects values (?, ?, ?, ?, ?)", (1, 1.0, None, "1", bytes([1])))
        db.commit()
    finally:
        db.close()
    source = path.read_bytes()
    result = store["snapshot"]([path], path.parent / "audit")
    assert result["consistent"] and path.read_bytes() == source
    row, = result["tables"][str(path)]["objects"]
    assert type(row["integer_value"]) is int and type(row["real_value"]) is float
    assert row["missing_value"] is None and row["text_value"] == "1"
    assert row["binary_value"] == {"blob": "AQ=="}
    assert store["atom"](False) is False


def test_inspection_has_a_separate_validation_catalog():
    catalog = runpy.run_path(str(ROOT / "inspection/interface.py"))
    assert len(catalog["AX1_BY_NAME"]) == 19
    for tool in ("command_start", "screenshot"):
        with pytest.raises(ValueError):
            catalog["validate"](tool, {}, "ax")
    catalog["validate"]("observe", {}, "ax")
    with pytest.raises(ValueError):
        catalog["validate"]("observe", {"cursor": "stale"}, "ax")


def test_inspection_call_routes_through_the_operation_gate(tmp_path):
    from importlib import import_module

    service = import_module("env-images.macos.guest.inspection.ax_service").Service
    reader = service(object(), tmp_path / "events.jsonl")
    seen = []

    def dispatch(name, arguments, call_id):
        seen.append((name, arguments))
        return {"ok": True}

    reader._call = dispatch
    for name in ("observe", "click", "read_element_text"):
        assert reader.call(name, {})["ok"]
    assert [name for name, _ in seen] == ["observe", "click", "read_element_text"]
    assert [event["event"] for event in reader.events] == ["operation_start", "operation_end"] * 3


@pytest.mark.parametrize("app, operation", [("stickies", "clock_alarm"), ("clock", "import_file"),
                                             ("contacts", "command_start")])
def test_native_actions_cannot_cross_applications(tmp_path, app, operation):
    from importlib import import_module

    actions = import_module("env-images.macos.guest.inspection.actions")
    audit = tmp_path / "audit"
    with pytest.raises(ValueError, match="invalid application action"):
        actions.prepare({"app": app}, audit, [{"op": operation, "args": []}])
    assert not audit.exists()


def test_import_stays_inside_the_guest_workspace(tmp_path, monkeypatch):
    from importlib import import_module

    setup = import_module("env-images.macos.guest.setup")
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    source = tmp_path.resolve() / "outside.vcf"
    source.touch()
    with pytest.raises(ValueError, match="outside trial workspace"):
        setup.prepare(dict(app="contacts", collect=dict(app="contacts", audit_root=str(tmp_path.resolve() / "QA/log")),
                           setup=[dict(type="gui", actions=[dict(op="import_file", args=[str(source)])])]))


def test_contact_name_and_card_preservation():
    from importlib import import_module

    package = "env-images.macos.guest.inspection"
    formats = import_module(package + ".formats")
    name = import_module(package + ".contact_names").contact_display_name
    assert name("Last", "First", {"given_first": True}) == "First Last"
    assert name("Last", "First", {"given_first": False}) == "LastFirst"
    raw = b"BEGIN:VCARD\r\nN:Last;First;;;\r\nX-CUSTOM:Example\r\nEND:VCARD\r\n"
    card, = formats.parse(raw, "VCARD")
    assert formats.one(card, "N") == "Last;First;;;"
    assert formats.one(card, "X-CUSTOM") == "Example"


@pytest.mark.parametrize("variant", ["batch5", "batch6"])
def test_detailed_native_reader_preserves_envelope(variant, tmp_path, monkeypatch):
    from importlib import import_module

    collect = import_module("env-images.macos.guest.collect")
    reader = import_module("env-images.macos.guest.inspection.runtime")
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    data = {"complete": True, "running": False, "terminal_unavailable": "application_quit"}
    monkeypatch.setattr(reader, "collect", lambda cfg, ui_factory: dict(batch4=data, audit_path="example"))
    config = dict(app="clock" if variant == "batch6" else "stickies", batch4=True,
                  audit_root=str(tmp_path.resolve() / "QA/log"))
    config[variant] = True
    assert collect.inspect(config["app"], config) == {variant: data, "audit_path": "example"}


def test_malformed_file_inventory_is_a_failed_initial_check():
    from duplexcua.envs.macos.initial import initial_checks

    result = initial_checks({"files": ["unexpected"]}, [
        {"type": "finder_file_exists", "rel_path": "example", "name": "fixture"}])
    assert not result["passed"] and not result["checks"][0]["ok"]


@pytest.mark.parametrize("version,accepted", [("26.5.1", True), ("27.3.1", True), ("25.6", False), ("", False)])
def test_host_needs_macos_26_or_later(tmp_path, monkeypatch, version, accepted):
    import platform
    from duplexcua.envs.macos import image

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(platform, "mac_ver", lambda: (version, ("", "", ""), "arm64"))
    monkeypatch.setattr(image, "run", lambda *command: b"0.9.0\n" if command[0] == "lume" else
                        __import__("plistlib").dumps({"FilesystemType": "apfs"}))
    if accepted:
        image.check_host(tmp_path)
    else:
        with pytest.raises(ValueError, match="macOS 26 or later"):
            image.check_host(tmp_path)
