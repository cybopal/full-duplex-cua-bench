"""Builders of invented spreadsheet states for the ``calc.*`` check tests."""
import copy

from duplexcua.scoring.checks import registry
from duplexcua.scoring.checks import (calc_charts, calc_conditional, calc_formulas, calc_pdf,  # noqa: F401
                                      calc_pivot, calc_preservation, calc_rows, calc_workbook)

BOOK = "/work/Stock.ods"
WORKBOOK = {"workbook_path": BOOK, "workbook": "Stock.ods"}
RUNNER = registry.RegistryRunner()


def text(value, **more):
    return {"type": "TEXT", "value": None, "string": value, "formula": value, "number_format": "General",
            "back_color": -1, **more}


def number(value, **more):
    return {"type": "VALUE", "value": float(value), "string": str(value), "formula": str(value),
            "number_format": "General", "back_color": -1, **more}


def empty(**more):
    return {"type": "EMPTY", "value": None, "string": "", "formula": "", "number_format": "General",
            "back_color": -1, **more}


def sheet(name, rows, **more):
    return {"name": name, "rows": rows, **more}


def stock_rows():
    """A header and three records: name, kind, count, price."""
    return [[text("Name"), text("Kind"), text("Count"), text("Price")],
            [text("Bolt"), text("Metal"), number(4), number(2.5)],
            [text("Plank"), text("Wood"), number(2), number(9)],
            [text("Nail"), text("Metal"), number(50), number(0.1)]]


def keeper():
    return sheet("Keep", [[text("DO NOT TOUCH"), number(7)]])


def state(sheets=None, initial_sheets=None, url="file://" + BOOK, **more):
    """A state with one open workbook; the state before the trial holds ``initial_sheets`` (default: the
    stock sheet and the keeper sheet)."""
    before = [sheet("Stock", stock_rows()), keeper()] if initial_sheets is None else initial_sheets
    after = copy.deepcopy(before) if sheets is None else sheets
    return {"collect_ok": True, "collect_errors": [],
            "uno": {"ok": True, "documents": [{"url": url, "sheets": after}]},
            "workspace_files": {"Stock.ods": {"sha256": "aa"}, "seal.txt": {"sha256": "bb"}}, "pdfs": {},
            "initial": {"uno": {"ok": True, "documents": [{"url": url, "sheets": before}]},
                        "workspace_files": {"Stock.ods": {"sha256": "aa"}, "seal.txt": {"sha256": "bb"}}}, **more}


def document(st):
    return st["uno"]["documents"][0]


def named(st, name):
    return next(s for s in document(st)["sheets"] if s["name"] == name)


def run(fn, st, **params):
    """``[(name, ok)]`` of one entry on a state."""
    entry = {"fn": fn, "params": {**WORKBOOK, **params}}
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [entry], "")["checks"]]


def holds(fn, st, **params):
    """The outcome of an entry that yields exactly one check."""
    (_, ok), = run(fn, st, **params)
    return ok
