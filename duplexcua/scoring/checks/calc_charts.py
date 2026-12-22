"""Checks on the chart of a sheet: its type, title, source range, plotted data and placement.

A sheet lists its charts as ``{"diagram_type", "vertical", "title", "ranges": [[sheet, column, row, last
column, last row]], "categories", "series_labels", "series_data": [[value per series] per category],
"bounds": {"x", "y", "w", "h"}}`` and the bounds of its data range under a key of its own.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .calc_model import range_bounds, workbook
from .registry import Check, check, register

VALUE_TOLERANCE = 1e-4
COUNT_CHECK = "single_chart_on_sheet"
NO_CHART = "no chart"


def rectangles_overlap(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Whether two ``{"x", "y", "w", "h"}`` rectangles share any area."""
    return not (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


def _plots(chart: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    categories = chart.get("categories") or []
    data = chart.get("series_data") or []
    values = params["series_values"]
    ok = (categories == params["categories"]
          and chart.get("series_labels") == params["series_labels"]
          and len(data) == len(values)
          and all(len(row) == 1 and abs(float(row[0]) - values[index]) < VALUE_TOLERANCE
                  for index, row in enumerate(data)))
    return ok, {"categories": categories, "series_data": data}


@register("calc.chart")
def chart_checks(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``single_chart_on_sheet``, then five checks about the sheet's first chart, named by parameters (all
    failed when there is no chart):

    ``type_check``       its diagram type contains ``diagram_type`` and it is not drawn sideways
    ``title_check``      its title is ``title`` (text tier)
    ``source_check``     one of its source ranges is ``source_range``
    ``series_check``     it plots the categories ``categories`` and the one series ``series_labels`` with the
                         values ``series_values``
    ``placement_check``  it does not cover the data range, whose bounds the sheet holds under ``data_bounds``

    Parameters: the workbook, ``sheet``, the above.
    """
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    if sheet is None:
        return
    charts = sheet.get("charts") or []
    yield check(COUNT_CHECK, len(charts) == 1, len(charts))
    names = [params[key] for key in ("type_check", "title_check", "source_check", "series_check", "placement_check")]
    if not charts:
        for name in names:
            yield check(name, False, NO_CHART)
        return
    chart = charts[0]
    upright = params["diagram_type"] in chart.get("diagram_type", "") and (chart.get("vertical") is False)
    yield check(names[0], upright, {"type": chart.get("diagram_type"), "vertical": chart.get("vertical")})
    title = chart.get("title", "").strip()
    yield check(names[1], text_equal(params["title"], title, rules=MACOS_RULES), chart.get("title"))
    row, column, last_row, last_column = range_bounds(params["source_range"])
    from_source = any(area[1] == column and area[2] == row and area[3] == last_column and area[4] == last_row
                      for area in (chart.get("ranges") or []))
    yield check(names[2], from_source, chart.get("ranges"))
    plotted, detail = _plots(chart, params)
    yield check(names[3], plotted, detail)
    chart_bounds, data_bounds = chart.get("bounds"), sheet.get(params["data_bounds"])
    if chart_bounds and data_bounds:
        yield check(names[4], not rectangles_overlap(chart_bounds, data_bounds),
                    {"chart": chart_bounds, "data": data_bounds})
    else:
        yield check(names[4], False, {"reason": "bounds_missing", "chart": chart_bounds, "data": data_bounds})
