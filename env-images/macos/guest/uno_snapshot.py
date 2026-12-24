"""Capture both live state and the serialized document via LibreOffice."""

import json, os


def pv(name, value):
    from com.sun.star.beans import PropertyValue

    p = PropertyValue()
    p.Name = name
    p.Value = value
    return p


def enum(container):
    e = container.createEnumeration()
    while e.hasMoreElements():
        yield e.nextElement()


def props(obj, names):
    # Required fields must raise, never silently substitute a successful default.
    return {n: getattr(obj, n) for n in names.split()}


def chars(text):
    result = []
    for p in enum(text):
        if not p.supportsService("com.sun.star.text.Paragraph"):
            continue
        portions = []
        for x in enum(p):
            if hasattr(x, "String"):
                portions.append(
                    dict(
                        text=x.String,
                        **props(x, "CharHeight CharWeight CharPosture CharColor CharUnderline CharFontName"),
                    )
                )
        # Native save can merge adjacent equal portions.
        merged = []
        for x in portions:
            if merged and {k: v for k, v in merged[-1].items() if k != "text"} == {
                k: v for k, v in x.items() if k != "text"
            }:
                merged[-1]["text"] += x["text"]
            else:
                merged.append(x)
        result.append(
            dict(
                text=p.String,
                style=props(p, "ParaAdjust ParaLeftMargin ParaRightMargin ParaTopMargin ParaBottomMargin"),
                runs=merged,
            )
        )
    return result


def shape(s):
    v = dict(
        type=s.ShapeType,
        x=s.Position.X,
        y=s.Position.Y,
        w=s.Size.Width,
        h=s.Size.Height,
        rotation=s.RotateAngle,
    )
    for group in [("FillStyle", "FillColor"), ("LineStyle", "LineColor", "LineWidth")]:
        if s.getPropertySetInfo().hasPropertyByName(group[0]):
            v.update(props(s, " ".join(group)))
    if hasattr(s, "String"):
        v.update(text=s.String, paragraphs=chars(s.Text))
    # Fixture shapes contain text and rectangles, no external graphic streams.
    if hasattr(s, "GraphicURL") and s.GraphicURL:
        v["graphic_url"] = s.GraphicURL
    return v


def scalar(v):
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (tuple, list)):
        return [scalar(x) for x in v]
    if isinstance(v, dict):
        return {k: scalar(x) for k, x in v.items()}
    if hasattr(v, "value"):
        return v.value
    raise TypeError("Unserializable required UNO value: " + str(type(v)))


def snapshot(doc):
    if doc.supportsService("com.sun.star.text.TextDocument"):
        text = doc.Text
        tables = []
        for n in doc.TextTables.ElementNames:
            t = doc.TextTables.getByName(n)
            tables.append(
                dict(
                    rows=t.Rows.Count,
                    cols=t.Columns.Count,
                    repeat=t.RepeatHeadline,
                    header_count=t.HeaderRowCount,
                    cells={c: t.getCellByName(c).String for c in t.CellNames},
                )
            )
        bookmarks = {n: doc.Bookmarks.getByName(n).Anchor.String for n in doc.Bookmarks.ElementNames}
        bookmark_paragraphs = {}
        for n in doc.Bookmarks.ElementNames:
            anchor = doc.Bookmarks.getByName(n).Anchor
            c = anchor.Text.createTextCursorByRange(anchor)
            c.gotoStartOfParagraph(False)
            c.gotoEndOfParagraph(True)
            bookmark_paragraphs[n] = c.String
        fields = []
        for f in enum(doc.TextFields):
            item = dict(services=list(f.SupportedServiceNames), presentation=f.getPresentation(False))
            if f.supportsService("com.sun.star.text.TextField.GetReference"):
                item.update(props(f, "SourceName ReferenceFieldSource ReferenceFieldPart"))
                c = f.Anchor.Text.createTextCursorByRange(f.Anchor.getStart())
                c.gotoStartOfParagraph(True)
                item["prefix"] = c.String
            fields.append(item)
        cur = text.createTextCursor()
        cur.gotoStart(False)
        page = doc.StyleFamilies.getByName("PageStyles").getByName(cur.PageStyleName)
        body = []
        for x in enum(text):
            if x.supportsService("com.sun.star.text.TextTable"):
                body.append({"table": True})
            else:
                body.append({"text": x.String})
        return scalar(
            dict(
                kind="writer",
                body=body,
                paragraphs=chars(text),
                tables=tables,
                bookmarks=bookmarks,
                bookmark_paragraphs=bookmark_paragraphs,
                fields=fields,
                page=props(page, "Width Height IsLandscape LeftMargin RightMargin TopMargin BottomMargin"),
                extras=dict(
                    footnotes=[doc.Footnotes.getByIndex(i).String for i in range(doc.Footnotes.Count)],
                    endnotes=[doc.Endnotes.getByIndex(i).String for i in range(doc.Endnotes.Count)],
                    shapes=[shape(doc.DrawPage.getByIndex(i)) for i in range(doc.DrawPage.Count)],
                    header_on=page.HeaderIsOn,
                    footer_on=page.FooterIsOn,
                    header=page.HeaderText.String if page.HeaderIsOn else "",
                    footer=page.FooterText.String if page.FooterIsOn else "",
                ),
            )
        )
    if doc.supportsService("com.sun.star.sheet.SpreadsheetDocument"):

        def named_ranges(container):
            names = {}
            ranges = {}
            for n in container.ElementNames:
                nr = container.getByName(n)
                names[n] = nr.Content
                cells = nr.getReferredCells()
                if cells is not None:
                    a = cells.RangeAddress
                    ranges[n] = [a.Sheet, a.StartColumn, a.StartRow, a.EndColumn, a.EndRow]
                else:
                    # UNO returns None for a relative sheet reference even when
                    # the cell endpoints are absolute. Resolve only a literal
                    # range, never a formula, external URL or relative cells.
                    import re

                    m = re.fullmatch(
                        r"(?:(\$?(?:'[^']+'|[A-Za-z_][A-Za-z_0-9]*))\.)?\$([A-Z]+)\$(\d+):\$([A-Z]+)\$(\d+)",
                        nr.Content,
                    )
                    if m:
                        if m[1]:
                            sheet = m[1].lstrip("$").strip("'")
                            sheet_index = next(
                                (j for j, name in enumerate(doc.Sheets.ElementNames) if name == sheet), None
                            )
                        else:
                            sheet_index = int(nr.ReferencePosition.Sheet)

                        def column(s):
                            result = 0
                            for c in s:
                                result = result * 26 + ord(c) - 64
                            return result - 1

                        start_col, end_col = column(m[2]), column(m[4])
                        start_row, end_row = int(m[3]) - 1, int(m[5]) - 1
                        if (
                            sheet_index is not None
                            and 0 <= sheet_index < doc.Sheets.Count
                            and 0 <= start_col <= end_col
                            and 0 <= start_row <= end_row
                        ):
                            ranges[n] = [sheet_index, start_col, start_row, end_col, end_row]
            return names, ranges

        sheets = []
        for i in range(doc.Sheets.Count):
            sh = doc.Sheets.getByIndex(i)
            cursor = sh.createCursor()
            cursor.gotoEndOfUsedArea(False)
            a = cursor.RangeAddress
            if a.EndRow > 200 or a.EndColumn > 30:
                raise ValueError("Unexpectedly large used range")
            cells = {}
            for r in range(a.EndRow + 1):
                for c in range(max(a.EndColumn, 1) + 1):
                    x = sh.getCellByPosition(c, r)
                    va = x.Validation
                    num = doc.NumberFormats.getByKey(x.NumberFormat)
                    cells[f"{c},{r}"] = dict(
                        text=x.String,
                        value=x.Value,
                        formula=x.Formula,
                        type=x.Type.value,
                        format=num.FormatString,
                        style=scalar(
                            props(
                                x,
                                "CellBackColor CharHeight CharWeight CharColor HoriJustify VertJustify IsTextWrapped",
                            )
                        ),
                        validation=dict(
                            type=va.Type.value,
                            formula1=va.Formula1,
                            formula2=va.Formula2,
                            show_list=va.ShowList,
                            show_error=va.ShowErrorMessage,
                            alert=va.ErrorAlertStyle.value,
                            ignore_blank=va.IgnoreBlankCells,
                        ),
                    )

            def addr(x):
                return [x.Sheet, x.StartColumn, x.StartRow, x.EndColumn, x.EndRow]

            page = doc.StyleFamilies.getByName("PageStyles").getByName(sh.PageStyle)
            sheets.append(
                dict(
                    name=sh.Name,
                    visible=sh.IsVisible,
                    cells=cells,
                    print_ranges=[addr(x) for x in sh.PrintAreas],
                    repeat_rows=sh.PrintTitleRows,
                    title_rows=addr(sh.TitleRows),
                    page=props(
                        page,
                        "Width Height LeftMargin RightMargin TopMargin BottomMargin ScaleToPagesX ScaleToPagesY",
                    ),
                    row_heights=[sh.Rows.getByIndex(r).Height for r in range(a.EndRow + 1)],
                    col_widths=[sh.Columns.getByIndex(c).Width for c in range(max(a.EndColumn, 1) + 1)],
                    names=named_ranges(sh.NamedRanges)[0],
                    name_ranges=named_ranges(sh.NamedRanges)[1],
                )
            )
        names, ranges = named_ranges(doc.NamedRanges)
        return scalar(dict(kind="calc", sheets=sheets, names=names, name_ranges=ranges))
    if doc.supportsService("com.sun.star.presentation.PresentationDocument"):
        slides = []
        for i in range(doc.DrawPages.Count):
            p = doc.DrawPages.getByIndex(i)
            np = p.NotesPage
            ns = [np.getByIndex(j) for j in range(np.Count)]
            # Only notes body, exclude the slide thumbnail and footer/page-number placeholders.
            notes = [x.String for x in ns if x.ShapeType == "com.sun.star.presentation.NotesShape"]
            slides.append(
                dict(
                    name=p.Name,
                    width=p.Width,
                    height=p.Height,
                    visible=p.Visible,
                    shapes=[shape(p.getByIndex(j)) for j in range(p.Count)],
                    notes=notes,
                )
            )
        shows = {}
        cp = doc.CustomPresentations
        for name in cp.ElementNames:
            x = cp.getByName(name)
            shows[name] = [x.getByIndex(i).Name for i in range(x.Count)]
        return scalar(dict(kind="impress", slides=slides, shows=shows))
    raise ValueError("Unsupported document")


def saved_snapshot(desktop, p, suffix):
    import tempfile, os, shutil, uno

    fd, tmp = tempfile.mkstemp(suffix=suffix, prefix="bench11-disk-")
    os.close(fd)
    hidden = None
    try:
        shutil.copyfile(p, tmp)
        hidden = desktop.loadComponentFromURL(
            uno.systemPathToFileUrl(tmp),
            "_blank",
            0,
            (pv("Hidden", True), pv("ReadOnly", True), pv("UpdateDocMode", 0), pv("MacroExecutionMode", 4)),
        )
        if hidden is None:
            raise ValueError("Native saved document read failed")
        return snapshot(hidden)
    finally:
        if hidden:
            hidden.close(True)
        os.unlink(tmp)


def collect(desktop, suffix, source_paths=()):
    from urllib.parse import unquote, urlsplit

    out = []
    # Freeze the open-document enumeration before making hidden read-only copies.
    docs = [
        d for d in enum(desktop.Components) if hasattr(d, "getURL") and d.getURL().lower().endswith(suffix)
    ]
    roots = [os.path.expanduser("~/" + name) for name in ("Desktop", "Documents", "QA", "Downloads")]
    for doc in docs:
        url = doc.getURL()
        parts = urlsplit(url)
        p = unquote(parts.path)
        if parts.scheme != "file" or parts.netloc not in ("", "localhost") or os.path.realpath(p) != p:
            raise ValueError("non-canonical Office URL")
        if not any(p.startswith(root + "/") for root in roots):
            # Do not read, export or log the out-of-scope document.
            out.append({"outside_save": True})
            continue
        live = snapshot(doc)
        disk = saved_snapshot(desktop, p, suffix)
        out.append(dict(url=url, modified=doc.isModified(), live=live, disk=disk, source_only=False))
    known = {unquote(urlsplit(d["url"]).path) for d in out if "url" in d}
    for p in source_paths:
        if os.path.realpath(p) != p or not any(p.startswith(root + "/") for root in roots):
            raise ValueError("unexpected Office input path")
        if p not in known and os.path.isfile(p):
            disk = saved_snapshot(desktop, p, suffix)
            out.append(dict(url="file://" + p, modified=False, live=disk, disk=disk, source_only=True))
    return out


OUT_PATH = None
SUFFIX = None
DOCUMENT = None


def run(*args):
    import traceback

    try:
        out = {"documents": collect(XSCRIPTCONTEXT.getDesktop(), SUFFIX, [DOCUMENT])}
    except Exception:
        out = {"error": traceback.format_exc()}
    with open(OUT_PATH, "w", encoding="utf-8") as stream:
        json.dump(out, stream, ensure_ascii=False)


g_exportedScripts = (run,)
