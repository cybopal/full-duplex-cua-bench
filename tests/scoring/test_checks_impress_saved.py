"""A saved copy of a presentation: the file on disk against the open document."""
import pytest

from duplexcua.scoring.checks.impress_saved import PRESENTATION_FORMATS, saved_matches_open, saved_slides
from tests.scoring.impress_support import deck, run, state

NAMESPACES = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
              'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
              'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
              'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"')
COPY = {"copy_names": ["Deck v2.odp", "Deck v2.fodp"], "workspace_dir": "/work", "copy_path": "/work/Deck v2.odp"}
HELD = {"copy_file_created": True, "copy_saved_content_matches_live": True, "copy_doc_open": True}


def page(title, *texts, notes="Spoken"):
    frames = ('<draw:frame presentation:class="title"><draw:text-box>'
              f"<text:p>{title}</text:p></draw:text-box></draw:frame>")
    frames += "".join(f"<draw:frame><draw:text-box>{text}</draw:text-box></draw:frame>" for text in texts)
    return (f"<draw:page>{frames}<presentation:notes><draw:frame><draw:text-box><text:p>{notes}</text:p>"
            "</draw:text-box></draw:frame></presentation:notes></draw:page>")


def content(*pages):
    return (f"<office:document-content {NAMESPACES}><office:body><office:presentation>{''.join(pages)}"
            "</office:presentation></office:body></office:document-content>")


def saved_file(document, **more):
    pages = [page(item["title"], *(f"<text:p>{body}</text:p>" for body in item["bodies"]))
             for item in document["slides"]]
    return {"format": PRESENTATION_FORMATS[0], "content_xml": content(*pages), **more}


def copied(name="Deck v2.odp"):
    document = deck(url=f"file:///work/{name}")
    files = {"Deck.odp": saved_file(deck()), name: saved_file(document)}
    return state(deck(), document, workspace_files=files), document


def test_saved_slides_read_titles_and_shape_texts_but_no_notes():
    xml = content(page("One", "<text:p>a<text:s/>b<text:s text:c='3'/>c</text:p><text:p>d<text:tab/>e"
                              "<text:line-break/>f <text:span>g</text:span> h</text:p>", "<text:p> </text:p>"),
                  page("Two"))
    assert saved_slides(xml) == [{"title": "One", "texts": ["One", "a b c d e f g h"]},
                                 {"title": "Two", "texts": ["Two"]}]
    assert saved_slides(f"<office:document-content {NAMESPACES}/>") == []


def test_saved_matches_open():
    document = deck()
    assert saved_matches_open(saved_file(document), document) == (True, {"bad_pages": []})
    document["slides"][2]["shapes"][1]["text"] = "edited"
    assert saved_matches_open(saved_file(deck()), document) == (False, {"bad_pages": [3]})
    retitled = deck()
    retitled["slides"][0]["title"] = "Other"
    assert saved_matches_open(saved_file(deck()), retitled)[1] == {"bad_pages": [1]}
    assert saved_matches_open(saved_file(deck(["Intro"])), deck())[1] == {"reason": "saved page count differs"}
    assert not saved_matches_open({"content_xml": content()}, {"slides": []})[0]


def test_an_unreadable_file_never_matches():
    for file in ({}, {"content_xml": "<broken"}, {"content_xml": None}, {"content_xml": content(page(
            "One", "<text:p><text:s text:c='many'/></text:p>"))}):
        ok, detail = saved_matches_open(file, deck())
        assert not ok and "missing_evidence" in detail, file
    assert "missing_evidence" in saved_matches_open(saved_file(deck()), {"slides": None})[1]
    with pytest.raises(AttributeError):
        saved_matches_open(None, deck())
    with pytest.raises(AttributeError):
        saved_matches_open(saved_file(deck()), {"slides": [None] * 4})


def test_copy_saved():
    collected, document = copied()
    assert run("impress.copy_saved", collected, **COPY) == HELD
    assert run("impress.copy_saved", copied("deck-V2.fodp")[0], **COPY) == HELD
    collected["workspace_files"]["Deck v2.odp"]["format"] = "flat_odf_presentation"
    assert run("impress.copy_saved", collected, **COPY) == HELD
    collected["workspace_files"]["Deck v2.odp"]["format"] = "pdf"
    assert run("impress.copy_saved", collected, **COPY) == {**HELD, "copy_file_created": False}


def test_two_copies_or_none():
    collected, _ = copied()
    collected["workspace_files"]["Deck V2.fodp"] = saved_file(deck())
    assert run("impress.copy_saved", collected, **COPY) == {
        "copy_file_created": False, "copy_saved_content_matches_live": False, "copy_doc_open": True}
    assert run("impress.copy_saved", state(deck(), workspace_files={"Deck.odp": saved_file(deck())}), **COPY) == {
        "copy_file_created": False, "copy_saved_content_matches_live": False, "copy_doc_open": False}


def test_the_copy_must_be_saved_as_shown():
    collected, document = copied()
    document["modified"] = True
    assert run("impress.copy_saved", collected, **COPY) == {**HELD, "copy_saved_content_matches_live": False}
    document["modified"] = None
    assert run("impress.copy_saved", collected, **COPY) == {**HELD, "copy_saved_content_matches_live": False}
    document["modified"] = False
    document["slides"][0]["title"] = "Unsaved"
    assert run("impress.copy_saved", collected, **COPY) == {**HELD, "copy_saved_content_matches_live": False}


def test_a_saved_but_closed_copy():
    collected, _ = copied()
    collected["uno"]["documents"].pop()
    assert run("impress.copy_saved", collected, **COPY) == {
        "copy_file_created": True, "copy_saved_content_matches_live": False, "copy_doc_open": False}


def test_unreadable_states_are_errors():
    collected, _ = copied()
    with pytest.raises(AttributeError):
        run("impress.copy_saved", {**collected, "uno": {**collected["uno"], "active_url": 7}}, **COPY)
    elsewhere = {**collected, "uno": {**collected["uno"], "active_url": "file:///x"}}
    assert run("impress.copy_saved", elsewhere, **COPY) == HELD
    with pytest.raises(AttributeError):
        run("impress.copy_saved", {**collected, "workspace_files": {"Deck v2.odp": "x"}}, **COPY)
    with pytest.raises(TypeError):
        run("impress.copy_saved", {"uno": {"documents": None}, "workspace_files": {}}, **COPY)
    with pytest.raises(AttributeError):
        run("impress.copy_saved", {**collected, "workspace_files": ["Deck v2.odp"]}, **COPY)
