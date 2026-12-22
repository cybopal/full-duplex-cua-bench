"""State views of the final-state verdict: Office facts, the Finder volume, two tasks in one trial."""
import copy

from duplexcua.scoring.final_state import odf_flat
from duplexcua.scoring.final_state.finder_volume import with_volume_facts
from duplexcua.scoring.final_state.office import comparable, disk_incomplete, office_view, persistent_content
from duplexcua.scoring.final_state.pair_scope import own_scope, target_paths, target_records

WORK = "/work"
DOC = "file:///work/plan.odt"
RULES = {"tasks": {}, "shared_reminder_list": "Keep", "shared_reminder_title": "Keep me",
         "directories": {"desktop_files": "/desk", "downloads_files": "/down"}}


def uno_state(comments=(), extra_documents=(), **more):
    documents = [{"url": DOC, "comments": list(comments), "modified": False, "word_count": 3}, *extra_documents]
    return {"collect_ok": True, "uno": {"ok": True, "documents": documents},
            "workspace_files": {"plan.odt": {"type": "file", "sha256": "s1", "format": "odt", "ino": 4}},
            "pdfs": {"/work/out.pdf": None}, "extra_files": {}, **more}


def test_office_view_limits_documents_and_derives_facts():
    foreign = {"url": "file:///elsewhere/other.odt"}
    state = uno_state([{"content": " Agreed ", "anchor_text": "start "}], [foreign])
    state["initial"] = uno_state(extra_documents=[foreign])
    view = office_view(state, {"document": "/work/plan.odt"}, WORK + "/", {})
    assert [d["url"] for d in view["uno"]["documents"]] == [DOC]
    assert [d["url"] for d in view["initial"]["uno"]["documents"]] == [DOC]
    office = view["office"]
    assert office["pdfs"] == {"/work/out.pdf": {"exists": False}}
    assert office["comments_count"] == 1 and office["comment"] == {"content": "Agreed", "anchor_text": "start"}
    assert office["persistent"]["workspace_files"] == {"plan.odt": {"type": "file", "sha256": "s1", "format": "odt"}}
    assert office["persistent"]["documents"] == [{"url": DOC, "comments": [{"content": " Agreed ", "anchor_text": "start "}]}]
    assert view["initial_office"]["persistent"]["documents"] == [{"url": DOC, "comments": []}]
    assert "office" not in state and len(state["uno"]["documents"]) == 2


def test_unreadable_files_leave_persistent_unknown():
    state = uno_state()
    state["workspace_files"]["plan.odt"] = {"read_error": "denied"}
    state["initial"] = uno_state()
    view = office_view(state, {"document": "/work/plan.odt"}, WORK, {})
    assert "persistent" not in view["office"] and view["initial_office"] == {}
    assert disk_incomplete({"collect_ok": True, "workspace_files": None, "pdfs": {}, "extra_files": {}}, "") is False
    assert disk_incomplete({"collect_ok": True, "workspace_files": None, "pdfs": {}, "extra_files": {}}, WORK) is True
    assert disk_incomplete({"collect_ok": False, "pdfs": {"a.pdf": None}}) is True


def test_unsaved_document_task_reads_the_one_untitled_document():
    state = uno_state(extra_documents=[{"url": "", "comments": [{"content": "x"}]}])
    view = office_view(state, {"source_path": "/work/plan.odt"}, WORK, {"unsaved_document": True})
    assert view["office"]["comments_count"] == 1 and len(view["uno"]["documents"]) == 2


def native_state(fmt="0.00", body_text="Tail"):
    snapshot = {"body": [{"text": "Head"}, {"text": body_text}],
                "sheets": [{"names": [], "cells": {"1,9": {"type": "FORMULA", "format": fmt}}}], "names": []}
    return {"collect_ok": True,
            "batch3": {"documents": [{"url": DOC, "live": snapshot, "modified": True},
                                     {"url": "file:///work/src.odt", "source_only": True}],
                       "files": {"/work/plan.odt": {"sha256": "s"}, "/out/plan.pdf": {"sha256": "p"}, "/x/y": {}}}}


def test_native_snapshots_fill_the_collected_keys_and_milestones():
    notes = {"native": True, "milestones": [{"name": "two_decimals", "rule": "two_decimal_format", "cell": "1,9",
                                             "named_range": "Costs"}]}
    params = {"document": "/work/plan.odt", "output": "/out/plan.pdf"}
    view = office_view(native_state(), params, WORK, notes)
    assert view["uno"]["ok"] is True and [d["url"] for d in view["uno"]["documents"]] == [DOC]
    assert view["workspace_files"] == {"plan.odt": {"sha256": "s"}} and view["pdfs"] == {"/out/plan.pdf": {"sha256": "p"}}
    assert view["office"]["milestones"] == {"two_decimals": True} and view["office"]["tail_text"] == "Tail"
    assert office_view(native_state("0.0"), params, WORK, notes)["office"]["milestones"] == {"two_decimals": False}
    unreadable = native_state()
    del unreadable["batch3"]["documents"][0]["live"]["names"]
    assert office_view(unreadable, params, WORK, notes)["office"]["milestones"] == {}
    assert "milestones" not in office_view(native_state(), params, WORK, {})["office"]


def test_persistent_content_and_comparability():
    xml = ('<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
           'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
           'xmlns:rev="http://openoffice.org/2009/office"><text:p rev:rsid="{}">Hello</text:p></office:document>')
    def state(rsid):
        full = {"format": "odf-flat-v1", "canonical_xml": xml.format(rsid), "sha256": rsid}
        return {"collect_ok": True, "uno": {"ok": True, "documents": [{"url": DOC, "full_document": full}]},
                "workspace_files": {}, "pdfs": {}, "extra_files": {"/e": {"sha256": "x", "size": 3}}}
    assert persistent_content(state("001")) == persistent_content(state("002"))
    assert persistent_content(state("001"))["extra_files"] == {"/e": {"exists": True, "sha256": "x"}}
    assert comparable(state("001"), state("002"), WORK) and not comparable(state("001"), {}, WORK)
    assert not comparable(state("001"), uno_state(), WORK)
    broken = state("001")
    broken["uno"]["documents"][0]["full_document"]["canonical_xml"] = "<a>"
    assert persistent_content(broken)["documents"][0]["full_document"]["sha256"] == "001"


def test_flat_xml_drops_revision_marks_and_alias_styles():
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:rev="http://openoffice.org/2009/office"')
    edited = (f'<office:document {ns}><office:automatic-styles>'
              '<style:style style:name="P9" style:family="paragraph" style:parent-style-name="Body">'
              '<style:text-properties rev:rsid="7"/></style:style>'
              '<style:style style:name="T1" style:family="text"><style:text-properties rev:rsid="8"/></style:style>'
              '</office:automatic-styles><text:p text:style-name="P9">One <text:span text:style-name="T1">two</text:span>'
              ' three</text:p></office:document>')
    plain = (f'<office:document {ns}><office:automatic-styles></office:automatic-styles>'
             '<text:p text:style-name="Body">One two three</text:p></office:document>')
    assert odf_flat.normalized(edited) == odf_flat.normalized(plain)
    twice = edited.replace('style:name="T1"', 'style:name="P9"').replace('style:family="text"', 'style:family="paragraph"')
    for bad in ("<a>", twice):
        try:
            odf_flat.normalized(bad)
        except odf_flat.PARSE_ERRORS:
            continue
        raise AssertionError("expected a parse error")


def test_finder_volume_facts():
    volume = {"name": "Disk", "image_suffixes": ["Disk.dmg"]}
    mounted = {"volumes": {"mounted": ["Disk"], "attached_images": []}, "dmg_audit": {"files": {"a": 1}},
               "initial": {"volumes": {"mounted": [], "attached_images": [{"image_path": "/x/Disk.dmg"}]},
                           "dmg_audit": {"files": {"a": 1}}}}
    view = with_volume_facts(mounted, volume)
    assert (view["volume_present"], view["volume_attached"], view["volume_files"]) == (True, True, {"a": 1})
    assert (view["initial"]["volume_present"], view["initial"]["volume_attached"], view["initial"]["volume_files"]) == (
        False, True, None)
    assert "volume_present" not in mounted and with_volume_facts({"files": {}}, volume) == {"files": {}}


def side(app="notes", params=None, workspace=None, **notes):
    return {"app": app, "params": params or {}, "workspace": workspace, "notes": notes}


def test_declared_targets():
    params = {"mutable": ["/w/m.txt"], "output": "/desk/out.pdf", "document": "relative.odt", "source": "/w/src.txt",
              "changes": [{"collection": "items", "add": {"title": "New"}},
                          {"collection": "items", "key": "title", "value": "Old", "set": {"title": "Renamed"}},
                          {"collection": "tags", "add": "plain"}]}
    assert target_paths("notes", params) == {"/w/m.txt", "/desk/out.pdf"}
    assert target_paths("textedit", params) == {"/w/m.txt", "/desk/out.pdf", "/w/src.txt"}
    assert target_records(params) == [("items", "title", "New"), ("items", "title", "Old"),
                                      ("items", "title", "Renamed"), ("tags", None, "plain")]


def test_own_scope_removes_only_the_other_tasks_targets():
    state = {"batch4": {"files": {"/desk/out.pdf": 1, "/w/keep": 2}, "items": [{"title": "Mine"}, {"title": "Theirs"}],
                        "documents": [{"path": "/desk/out.pdf"}, {"url": "file:///w/keep"}]},
             "workspace_files": {"src/a.ts": 1, "src/b.ts": 2}, "desktop_files": ["out.pdf", "other.pdf"],
             "initial": {"batch4": {"items": [{"title": "Theirs"}, {"title": "Shared"}]}, "desktop_files": ["out.pdf"]}}
    own = side("code", {"changes": [{"collection": "items", "key": "title", "value": "Shared"}]}, "/w",
               workspace_paths=["src/a.ts"])
    other = side("code", {"output": "/desk/out.pdf",
                          "changes": [{"collection": "items", "key": "title", "value": "Theirs"},
                                      {"collection": "items", "key": "title", "value": "Shared"}]}, "/w",
                 workspace_paths=["src/b.ts"])
    view, scope = own_scope(state, own, other, RULES)
    assert view["batch4"]["files"] == {"/w/keep": 2} and view["batch4"]["items"] == [{"title": "Mine"}]
    assert view["batch4"]["documents"] == [{"url": "file:///w/keep"}] and view["workspace_files"] == {"src/a.ts": 1}
    assert view["desktop_files"] == ["other.pdf"] and view["initial"]["desktop_files"] == []
    assert view["initial"]["batch4"]["items"] == [{"title": "Shared"}]
    assert scope == {"counterpart_paths": ["/desk/out.pdf", "src/b.ts"], "counterpart_objects": [["items", "title", "Theirs"]],
                     "counterpart_playlist": None, "counterpart_import_ids": []}
    assert state["batch4"]["items"] == [{"title": "Mine"}, {"title": "Theirs"}]


def test_own_scope_for_reminders_and_music():
    native = {"calendars": [{"id": "c1", "name": "Theirs"}, {"id": "c2", "name": "Keep"}, {"id": "c3", "name": "Mine"}],
              "items": [{"id": "i1", "calendar": "c1", "title": "a"}, {"id": "i2", "calendar": "c1", "title": "Keep me"},
                        {"id": "i3", "calendar": "c3", "title": "b"}]}
    current = copy.deepcopy(native)
    current["calendars"].append({"id": "c9", "name": "Fresh"})
    current["items"].append({"id": "i9", "calendar": "c9", "title": "First"})
    state = {"batch3": {"native": current}, "initial": {"batch3": {"native": native}}}
    own = side("reminders", {"initial": {"lists": ["Mine", "Keep"]}})
    other = side("reminders", {"initial": {"lists": ["Theirs", "Keep"]}}, reminder_lists=["Fresh"],
                 reminder_created={"list": "Fresh", "title": "First"})
    view, scope = own_scope(state, own, other, RULES)
    assert [c["id"] for c in view["batch3"]["native"]["calendars"]] == ["c2", "c3"]
    assert [i["id"] for i in view["batch3"]["native"]["items"]] == ["i2", "i3"]
    assert scope["counterpart_reminder_calendar_ids"] == ["c1"] and scope["counterpart_new_reminder_item_ids"] == ["i9"]

    library = {"playlists": [{"name": "Set", "members": ["t1", "t2"]}, {"name": "Other", "members": []}],
               "tracks": [{"id": "t1"}, {"id": "t2"}]}
    state = {"batch3": {"native": library}, "initial": {"batch3": {"native": {"tracks": [{"id": "t1"}], "playlists": []}}}}
    view, scope = own_scope(state, side("music", playlist="Other"), side("music", playlist="Set", playlist_imports=True), RULES)
    assert [p["name"] for p in view["batch3"]["native"]["playlists"]] == ["Other"]
    assert view["batch3"]["native"]["tracks"] == [{"id": "t1"}] and scope["counterpart_import_ids"] == ["t2"]
    same = side("music", {"playlist_name": "Set"})
    assert own_scope(state, same, side("music", {"playlist_name": "Set"}), RULES)[1]["counterpart_playlist"] is None
