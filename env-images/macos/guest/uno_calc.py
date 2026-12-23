"""Read-only LibreOffice macro executed by the running application."""

import json, os, re, traceback

OUT_PATH = None
MEASURE_RANGE = None


def prop(obj, name, default=None):
    try:
        return obj.getPropertyValue(name)
    except Exception:
        try:
            return getattr(obj, name)
        except Exception:
            return default


def read_filter_desc(fd):
    fields = []
    if fd is None:
        return fields
    try:
        for ff in fd.getFilterFields() or ():
            op = getattr(ff, "Operator", None)
            fields.append(
                {
                    "field": int(getattr(ff, "Field", -1)),
                    "operator": str(op.value if hasattr(op, "value") else op),
                    "is_numeric": bool(getattr(ff, "IsNumeric", False)),
                    "numeric_value": float(getattr(ff, "NumericValue", 0.0)),
                    "string_value": str(getattr(ff, "StringValue", "")),
                }
            )
    except Exception:
        pass
    try:
        if not fields and hasattr(fd, "getFilterFields2"):
            for ff in fd.getFilterFields2() or ():
                op = getattr(ff, "Operator", None)
                fields.append(
                    {
                        "field": int(getattr(ff, "Field", -1)),
                        "operator": str(op.value if hasattr(op, "value") else op),
                        "is_numeric": bool(getattr(ff, "IsNumeric", False)),
                        "numeric_value": float(getattr(ff, "NumericValue", 0.0)),
                        "string_value": str(getattr(ff, "StringValue", "")),
                    }
                )
    except Exception:
        pass
    return fields


def read_calc_doc(doc):
    url = doc.getURL()
    runtime_uid = str(prop(doc, "RuntimeUID", "") or "")
    ctrl = doc.getCurrentController()
    active_sheet_name = None
    split_mode = {}
    per_sheet_freeze = {}
    if ctrl is not None:
        try:
            active_sheet_name = ctrl.getActiveSheet().getName()
        except Exception:
            pass
        try:
            view_data = str(ctrl.getViewData() or "")
            split_mode = {
                "has_frozen_panes": bool(ctrl.hasFrozenPanes()),
                "split_row": int(ctrl.getSplitRow()),
                "split_column": int(ctrl.getSplitColumn()),
                "view_data": view_data,
            }
            vparts = view_data.split(";")
            for si_v in range(max(0, len(vparts) - 3)):
                vals = re.split(r"[/+]", vparts[3 + si_v])
                if len(vals) >= 6 and all(v.isdigit() for v in vals[:6]):
                    h_mode, v_mode, fx, fy = int(vals[2]), int(vals[3]), int(vals[4]), int(vals[5])
                    fr_r = fy if v_mode == 2 else 0
                    fr_c = fx if h_mode == 2 else 0
                    per_sheet_freeze[si_v] = {
                        "has_frozen_panes": bool(v_mode == 2 or h_mode == 2),
                        "frozen_rows": fr_r,
                        "frozen_columns": fr_c,
                    }
            if len(vparts) >= 4 and vparts[1].isdigit():
                act_idx = int(vparts[1])
                if act_idx in per_sheet_freeze:
                    split_mode["frozen_rows"] = per_sheet_freeze[act_idx]["frozen_rows"]
                    split_mode["frozen_columns"] = per_sheet_freeze[act_idx]["frozen_columns"]
        except Exception:
            pass

    num_formats = doc.getNumberFormats()
    sheets_out = []
    sheets = doc.getSheets()
    for si in range(sheets.getCount()):
        sh = sheets.getByIndex(si)
        sname = sh.getName()
        cursor = sh.createCursor()
        cursor.gotoStartOfUsedArea(False)
        cursor.gotoEndOfUsedArea(True)
        ra = cursor.getRangeAddress()
        max_col = min(int(ra.EndColumn), 15)
        max_row = min(int(ra.EndRow), 130)

        rows_data = []
        row_hidden = []
        sh_rows = sh.getRows()
        for r in range(max_row + 1):
            try:
                is_vis = bool(prop(sh_rows.getByIndex(r), "IsVisible", True))
            except Exception:
                is_vis = True
            row_hidden.append(not is_vis)
            row_cells = []
            for c in range(max_col + 1):
                cell = sh.getCellByPosition(c, r)
                ct = cell.getType().value
                nf_key = prop(cell, "NumberFormat", 0)
                nf_str = ""
                nf_type = 0
                try:
                    nf_obj = num_formats.getByKey(nf_key)
                    nf_str = str(prop(nf_obj, "FormatString", ""))
                    nf_type = int(prop(nf_obj, "Type", 0) or 0)
                except Exception:
                    pass
                bg = prop(cell, "CellBackColor", -1)
                row_cells.append(
                    {
                        "type": str(ct),
                        "value": cell.getValue() if str(ct) in ("VALUE", "FORMULA") else None,
                        "string": cell.getString(),
                        "formula": cell.getFormula(),
                        "number_format": nf_str,
                        "number_format_type": nf_type,
                        "back_color": int(bg) if bg is not None else -1,
                    }
                )
            rows_data.append(row_cells)

        # Conditional formats
        cond_formats = []
        try:
            cfl = prop(sh, "ConditionalFormats", None)
            if cfl is not None:
                for cf in cfl.getConditionalFormats():
                    ranges_str = ""
                    range_addrs = []
                    try:
                        robj = prop(cf, "Range", None)
                        if robj is not None:
                            ranges_str = str(robj.getRangeAddressesAsString() or "")
                            for ra_item in robj.getRangeAddresses():
                                range_addrs.append(
                                    [
                                        int(ra_item.Sheet),
                                        int(ra_item.StartColumn),
                                        int(ra_item.StartRow),
                                        int(ra_item.EndColumn),
                                        int(ra_item.EndRow),
                                    ]
                                )
                    except Exception:
                        pass
                    entries = []
                    for ei in range(cf.getCount()):
                        entry = cf.getByIndex(ei)
                        entries.append(
                            {
                                "type": int(entry.getType())
                                if hasattr(entry, "getType")
                                else int(prop(entry, "Type", -1) or -1),
                                "operator": int(prop(entry, "Operator", -1) or -1),
                                "formula1": str(prop(entry, "Formula1", "")),
                                "formula2": str(prop(entry, "Formula2", "")),
                                "style_name": str(prop(entry, "StyleName", "")),
                            }
                        )
                    cond_formats.append(
                        {"ranges": ranges_str, "range_addrs": range_addrs, "entries": entries}
                    )
        except Exception:
            pass

        # Charts (including actual categories & series values)
        charts_out = []
        try:
            charts = sh.getCharts()
            for ci in range(charts.getCount()):
                ch = charts.getByIndex(ci)
                cinfo = {
                    "name": str(ch.getName()),
                    "ranges": [
                        [int(r.Sheet), int(r.StartColumn), int(r.StartRow), int(r.EndColumn), int(r.EndRow)]
                        for r in ch.getRanges()
                    ],
                }
                try:
                    emb = ch.getEmbeddedObject()
                    if emb is not None:
                        title_obj = emb.getTitle()
                        cinfo["title"] = str(prop(title_obj, "String", "")) if title_obj else ""
                        diag = emb.getDiagram()
                        cinfo["diagram_type"] = str(diag.getDiagramType()) if diag else ""
                        cinfo["vertical"] = bool(prop(diag, "Vertical", False)) if diag else False
                        try:
                            cdata = emb.getData()
                            if cdata is not None:
                                cinfo["categories"] = [str(x) for x in (cdata.getRowDescriptions() or ())]
                                cinfo["series_labels"] = [
                                    str(x) for x in (cdata.getColumnDescriptions() or ())
                                ]
                                cinfo["series_data"] = [
                                    [float(v) for v in row] for row in (cdata.getData() or ())
                                ]
                        except Exception:
                            pass
                except Exception:
                    pass
                try:
                    dp = sh.getDrawPage()
                    for di in range(dp.getCount()):
                        shape = dp.getByIndex(di)
                        if prop(shape, "PersistName", "") == ch.getName():
                            pos = shape.getPosition()
                            sz = shape.getSize()
                            cinfo["bounds"] = {
                                "x": int(pos.X),
                                "y": int(pos.Y),
                                "w": int(sz.Width),
                                "h": int(sz.Height),
                            }
                except Exception:
                    pass
                charts_out.append(cinfo)
        except Exception:
            pass

        # Pivot tables (DataPilotTables)
        pivots_out = []
        try:
            dpt = sh.getDataPilotTables()
            for pi in range(dpt.getCount()):
                pt = dpt.getByIndex(pi)
                sr = pt.getSourceRange()
                orng = pt.getOutputRange()
                fields = []
                try:
                    flds = pt.getDataPilotFields()
                    for fi in range(flds.getCount()):
                        fld = flds.getByIndex(fi)
                        orient = prop(fld, "Orientation", None)
                        func = prop(fld, "Function", None)
                        fields.append(
                            {
                                "name": str(fld.getName()),
                                "orientation": str(orient.value if hasattr(orient, "value") else orient),
                                "function": str(func.value if hasattr(func, "value") else func),
                            }
                        )
                except Exception:
                    pass
                pivots_out.append(
                    {
                        "name": str(pt.getName()),
                        "source_range": [
                            int(sr.Sheet),
                            int(sr.StartColumn),
                            int(sr.StartRow),
                            int(sr.EndColumn),
                            int(sr.EndRow),
                        ],
                        "output_range": [
                            int(orng.Sheet),
                            int(orng.StartColumn),
                            int(orng.StartRow),
                            int(orng.EndColumn),
                            int(orng.EndRow),
                        ],
                        "fields": fields,
                    }
                )
        except Exception:
            pass

        # Print areas
        print_areas = []
        try:
            for pa in sh.getPrintAreas():
                print_areas.append(
                    [int(pa.Sheet), int(pa.StartColumn), int(pa.StartRow), int(pa.EndColumn), int(pa.EndRow)]
                )
        except Exception:
            pass

        # Data area bounds in 1/100 mm for chart overlap check
        bounds = {}
        if MEASURE_RANGE:
            key = MEASURE_RANGE.lower().replace(":", "_") + "_bounds"
            bounds[key] = None
            try:
                area = sh.getCellRangeByName(MEASURE_RANGE)
                pos = prop(area, "Position")
                sz = prop(area, "Size")
                if pos is not None and sz is not None:
                    bounds[key] = {"x": int(pos.X), "y": int(pos.Y), "w": int(sz.Width), "h": int(sz.Height)}
            except Exception:
                pass

        sheets_out.append(
            {
                "index": si,
                "name": sname,
                "code_name": str(prop(sh, "CodeName", "")),
                "used_end_col": int(ra.EndColumn),
                "used_end_row": int(ra.EndRow),
                "freeze": per_sheet_freeze.get(si),
                "row_hidden": row_hidden,
                "rows": rows_data,
                "conditional_formats": cond_formats,
                "charts": charts_out,
                "pivots": pivots_out,
                "print_areas": print_areas,
                **bounds,
            }
        )

    # Cell styles (for conditional formatting style background color lookup)
    cell_styles = {}
    try:
        cs_fam = doc.getStyleFamilies().getByName("CellStyles")
        for n in cs_fam.getElementNames():
            st = cs_fam.getByName(n)
            bg = prop(st, "CellBackColor", -1)
            if bg is not None and int(bg) != -1:
                cell_styles[str(n)] = {"back_color": int(bg)}
    except Exception:
        pass

    # Database ranges + filter descriptors (named AND anonymous per-sheet DB ranges)
    db_ranges = {}
    db_range_details = {}
    try:
        dbrs = prop(doc, "DatabaseRanges", None)
        if dbrs is not None:
            for n in dbrs.getElementNames():
                dr = dbrs.getByName(n)
                da = dr.getDataArea()
                area = [
                    int(da.Sheet),
                    int(da.StartColumn),
                    int(da.StartRow),
                    int(da.EndColumn),
                    int(da.EndRow),
                ]
                db_ranges[str(n)] = area
                fd_fields = []
                try:
                    fd_fields = read_filter_desc(dr.getFilterDescriptor())
                except Exception:
                    pass
                db_range_details[str(n)] = {
                    "area": area,
                    "auto_filter": bool(prop(dr, "AutoFilter", False)),
                    "filter_fields": fd_fields,
                }
    except Exception:
        pass

    # Also check sheet-level anonymous database ranges / sheet filter descriptors
    sheet_filters = {}
    try:
        for si in range(sheets.getCount()):
            sh = sheets.getByIndex(si)
            sname = sh.getName()
            sfields = []
            try:
                # Some Calc filters attach to UnnamedDatabaseRanges
                udb = prop(doc, "UnnamedDatabaseRanges", None)
                if udb is not None and udb.hasByTable(si):
                    dr = udb.getByTable(si)
                    da = dr.getDataArea()
                    uarea = [
                        int(da.Sheet),
                        int(da.StartColumn),
                        int(da.StartRow),
                        int(da.EndColumn),
                        int(da.EndRow),
                    ]
                    for ff in read_filter_desc(dr.getFilterDescriptor()):
                        ff["area"] = uarea
                        sfields.append(ff)
            except Exception:
                pass
            sheet_filters[sname] = sfields
    except Exception:
        pass

    return {
        "url": url,
        "runtime_uid": runtime_uid,
        "modified": bool(doc.isModified()),
        "active_sheet": active_sheet_name,
        "freeze": split_mode,
        "sheets": sheets_out,
        "cell_styles": cell_styles,
        "database_ranges": db_ranges,
        "database_range_details": db_range_details,
        "sheet_filters": sheet_filters,
    }


def run(*_args):
    out = {"ok": False, "documents": []}
    try:
        desk = XSCRIPTCONTEXT.getDesktop()
        active = desk.getCurrentComponent()
        out["active_url"] = active.getURL() if active else None
        enum = desk.getComponents().createEnumeration()
        while enum.hasMoreElements():
            comp = enum.nextElement()
            if comp.supportsService("com.sun.star.sheet.SpreadsheetDocument"):
                out["documents"].append(read_calc_doc(comp))
        out["ok"] = True
    except Exception as e:
        out["error"] = str(e)
        out["traceback"] = traceback.format_exc()
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)


g_exportedScripts = (run,)
