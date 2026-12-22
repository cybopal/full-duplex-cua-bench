"""Checks on the exported PDF of a spreadsheet task."""
import pytest

from duplexcua.scoring.checks.calc_pdf import exported_pdf, sums_in_label_order, sums_on_label_lines
from tests.scoring.calc_support import run, state

PATH = "/out/Stock Report.pdf"
SUMS = {"Metal": 15.0, "Wood": 18.25, "All": 33.25}
TOTALS = ["Total", "Sum of all"]
LINES = "Kind Price\nMetal 15\nWood 18.25\nTotal Result 33.25"


def record(text=LINES, **edit):
    return {"is_pdf_header": True, "page_count": 1, "size": 10, "pages": [{"text": text}],
            "has_vector_or_image_graphics": True, **edit}


def exported(pdfs=None, **more):
    return state(pdfs={PATH: record()} if pdfs is None else pdfs, **more)


@pytest.mark.parametrize("name", ["Stock Report.pdf", "stock report.pdf", "Stock-Report.pdf", "StockReport.PDF"])
def test_export_found_by_name_tier(name):
    st = exported({"/out/" + name: record()})
    assert exported_pdf(st, PATH) is st["pdfs"]["/out/" + name]


@pytest.mark.parametrize("path", ["/out/Stock Report.txt", "/out/Stock Report", "/out/Stock Report 2.pdf",
                                  "/other/Stock Report.pdf", "/out/sub/Stock Report.pdf"])
def test_other_files_are_not_the_export(path):
    assert exported_pdf(exported({path: record()}), PATH) is None


def test_two_candidates_are_no_export():
    assert exported_pdf(exported({PATH: record(), "/out/stock report.pdf": record()}), PATH) is None
    assert exported_pdf({}, PATH) is None and exported_pdf({"pdfs": None}, PATH) is None


def is_exported(st, **params):
    (name, ok), = run("calc.pdf_exported", st, pdf_path=PATH, **params)
    assert name == "pdf_exported"
    return ok


def test_pdf_exported():
    assert is_exported(exported())
    assert not is_exported(exported({})) and not is_exported(exported({PATH: None}))
    for edit in ({"is_pdf_header": False}, {"is_pdf_header": 1}, {"page_count": 0}, {"page_count": None}):
        assert not is_exported(exported({PATH: record(**edit)})), edit


def test_pdf_checks_gate_on_workbook_and_sheet():
    for fn, more in (("calc.pdf_exported", {}),
                     ("calc.pdf_text", {"required_text": [], "forbidden_text": [], "name": "n"}),
                     ("calc.pdf_sums", {"expected_region_sums": SUMS, "total_key": "All", "total_labels": TOTALS,
                                        "forbidden_text": [], "name": "n"})):
        assert run(fn, exported(url=""), pdf_path=PATH, **more) == []
        assert run(fn, exported(), pdf_path=PATH, only_with_sheet="Missing", **more) == []
        assert len(run(fn, exported(), pdf_path=PATH, only_with_sheet="Stock", **more)) == 1
        with pytest.raises(AttributeError):
            run(fn, exported(["x"]), pdf_path=PATH, **more)


def test_a_record_that_is_not_a_mapping_is_an_error_for_the_export_check_only():
    st = exported({PATH: "unreadable"})
    with pytest.raises(AttributeError):
        is_exported(st)
    assert run("calc.pdf_text", st, pdf_path=PATH, required_text=[], forbidden_text=[], name="n") == [("n", False)]


def has_text(st, required=("Metal", "18.25"), forbidden=("SECRET",)):
    (_, ok), = run("calc.pdf_text", st, pdf_path=PATH, required_text=list(required), forbidden_text=list(forbidden),
                   name="content")
    return ok


def test_pdf_text():
    assert has_text(exported())
    assert not has_text(exported(), required=("Metal", "Stone"))
    assert not has_text(exported({PATH: record(LINES + "\nSECRET")}))
    assert not has_text(exported({PATH: record(has_vector_or_image_graphics=False)}))
    assert not has_text(exported({PATH: record(pages=[])})) and not has_text(exported({}))
    two_pages = record(pages=[{"text": "Metal"}, {}, {"text": "18.25"}])
    assert has_text(exported({PATH: two_pages}))
    with pytest.raises(TypeError):
        has_text(exported({PATH: record(pages=[{"text": 5}])}))


def test_sums_on_label_lines():
    assert sums_on_label_lines(LINES, SUMS, "All", TOTALS)
    assert sums_on_label_lines("Metal 15.00\nWood 18.25\nSum of all 33.25", SUMS, "All", TOTALS)
    assert sums_on_label_lines("Metal 1,015\nWood 2,018.25\nTotal 3,033.25",
                               {"Metal": 1015.0, "Wood": 2018.25, "All": 3033.25}, "All", TOTALS)
    assert not sums_on_label_lines("Metal\n15\nWood 18.25\nTotal 33.25", SUMS, "All", TOTALS)
    assert not sums_on_label_lines("Metal 15\nWood 18.25\nAll 33.25", SUMS, "All", TOTALS)
    assert not sums_on_label_lines("Metal 15\nWood 18.3\nTotal 33.25", SUMS, "All", TOTALS)


def test_sums_in_label_order():
    assert sums_in_label_order("Kind Price\nMetal Wood 15\n18.25\nTotal Result 33.25", SUMS, "All", TOTALS)
    assert sums_in_label_order("Wood Metal 18.25 15 Total 33.25", SUMS, "All", TOTALS)
    assert sums_in_label_order("Metal Wood 7 15 18.25 2 33.25 Total", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Wood Metal 15 18.25 Total 33.25", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Metal Wood 15 18.25 33.25", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Metal Wood 15 18.25 Total", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Metal 15 18.25 Total 33.25", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Metal Wood 15 9 18.25 Total 33.25", SUMS, "All", TOTALS)
    assert not sums_in_label_order("Metal Wood", SUMS, "All", TOTALS)


def paired(st, forbidden=("SECRET",)):
    (_, ok), = run("calc.pdf_sums", st, pdf_path=PATH, expected_region_sums=SUMS, total_key="All",
                   total_labels=TOTALS, forbidden_text=list(forbidden), name="summary")
    return ok


def test_pdf_sums():
    assert paired(exported())
    assert paired(exported({PATH: record("Metal Wood 15 18.25 Total 33.25")}))
    assert not paired(exported({PATH: record("Metal 15\nWood 18.25")}))
    assert not paired(exported({PATH: record(LINES + "\nSECRET")}))
    assert not paired(exported({PATH: record(pages=None)})) and not paired(exported({}))
