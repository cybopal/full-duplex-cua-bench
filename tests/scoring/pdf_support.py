"""Synthetic PDF records for the tests of the PDF checks."""
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()


def page(text="", rotation=0, annotations=None, **more):
    return {"text": text, "rotation": rotation, "annotations": list(annotations or []), **more}


def pdf(*pages, **more):
    return {"exists": True, "is_pdf_header": True, "page_count": len(pages), "pages": list(pages), **more}


def texts(prefix, count):
    return [page(f"{prefix} {number}\n") for number in range(1, count + 1)]


def state(final, initial=None, **more):
    """A collected state holding the PDF records ``final`` and, before the trial, ``initial``."""
    out = {"pdfs": final, **more}
    if initial is not None:
        out["initial"] = {"pdfs": initial}
    return out


def run(fn, collected, params):
    """``{check name: ok}`` in emission order."""
    result = RUNNER.run("x", collected, [{"fn": fn, "params": params}], "")
    return {c["name"]: c["ok"] for c in result["checks"]}
