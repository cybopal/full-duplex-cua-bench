"""Read-only LibreOffice macro executed by the running application."""

import json, os, traceback

OUT_PATH = None


def prop(obj, name, default=None):
    try:
        return obj.getPropertyValue(name)
    except Exception:
        try:
            return getattr(obj, name)
        except Exception:
            return default


def read_writer_doc(doc):
    url = doc.getURL()
    runtime_uid = str(prop(doc, "RuntimeUID", "") or "")
    text = doc.getText()
    body_text = text.getString()
    ctrl = None
    vc = None
    saved_vc_start = None
    try:
        ctrl = doc.getCurrentController()
        if ctrl is not None:
            vc = ctrl.getViewCursor()
            if vc is not None:
                saved_vc_start = vc.getStart()
    except Exception:
        vc = None

    paras = []
    enum = text.createEnumeration()
    idx = 0
    used_page_styles = set()
    page_styles_by_page = {}

    while enum.hasMoreElements():
        el = enum.nextElement()
        if el.supportsService("com.sun.star.text.Paragraph"):
            p_text = el.getString()
            p_style = prop(el, "ParaStyleName", "")
            outline = prop(el, "OutlineLevel", 0)
            btype = prop(el, "BreakType", None)
            btype_val = str(btype.value) if hasattr(btype, "value") else str(btype or "NONE")
            pdesc = prop(el, "PageDescName", "") or ""
            pnum_off = prop(el, "PageNumberOffset", None)
            if pdesc:
                used_page_styles.add(pdesc)
            list_id = prop(el, "ListId", "") or ""
            num_level = prop(el, "NumberingLevel", -1)
            num_is_num = prop(el, "NumberingIsNumber", False)
            num_style = prop(el, "NumberingStyleName", "") or ""
            num_label = prop(el, "ListLabelString", "") or ""
            para_bottom = prop(el, "ParaBottomMargin", 0)
            para_adjust = prop(el, "ParaAdjust", 0)
            para_adjust_val = str(para_adjust.value) if hasattr(para_adjust, "value") else str(para_adjust)

            para_page = None
            para_actual_page_style = ""
            if vc is not None:
                try:
                    vc.gotoRange(el.getStart(), False)
                    para_page = int(vc.getPage())
                    para_actual_page_style = str(prop(vc, "PageStyleName", "") or "")
                    if para_actual_page_style:
                        used_page_styles.add(para_actual_page_style)
                        if str(para_page) not in page_styles_by_page:
                            page_styles_by_page[str(para_page)] = para_actual_page_style
                except Exception:
                    pass

            portions = []
            penum = el.createEnumeration()
            in_del = 0
            in_ins = 0
            acc_parts = []
            rej_parts = []
            plain_parts = []
            while penum.hasMoreElements():
                pt = penum.nextElement()
                ptype = str(prop(pt, "TextPortionType", ""))
                pt_txt = pt.getString()
                p_info = {
                    "type": ptype,
                    "text": pt_txt,
                    "char_height": prop(pt, "CharHeight", None),
                    "char_color": prop(pt, "CharColor", None),
                    "hyperlink_url": prop(pt, "HyperLinkURL", "") or "",
                }
                if ptype == "Redline":
                    rtype = str(prop(pt, "RedlineType", "") or "")
                    is_start = bool(prop(pt, "IsStart", False))
                    p_info["redline_type"] = rtype
                    p_info["is_start"] = is_start
                    if rtype == "Delete":
                        in_del = in_del + 1 if is_start else max(0, in_del - 1)
                    elif rtype == "Insert":
                        in_ins = in_ins + 1 if is_start else max(0, in_ins - 1)
                elif ptype == "Text":
                    plain_parts.append(pt_txt)
                    if in_del == 0:
                        acc_parts.append(pt_txt)
                    if in_ins == 0:
                        rej_parts.append(pt_txt)
                portions.append(p_info)

            paras.append(
                {
                    "index": idx,
                    "text": p_text,
                    "plain_text": "".join(plain_parts),
                    "text_if_accepted": "".join(acc_parts),
                    "text_if_rejected": "".join(rej_parts),
                    "style": str(p_style),
                    "outline_level": int(outline or 0),
                    "break_type": btype_val,
                    "page_desc_name": str(pdesc),
                    "page_number_offset": int(pnum_off) if pnum_off is not None else None,
                    "page_number": para_page,
                    "actual_page_style": para_actual_page_style,
                    "list_id": str(list_id),
                    "numbering_level": int(num_level) if num_level is not None else -1,
                    "numbering_is_number": bool(num_is_num),
                    "numbering_style": str(num_style),
                    "list_label": str(num_label),
                    "para_bottom_margin_100mm": int(para_bottom or 0),
                    "para_adjust": para_adjust_val,
                    "char_height": prop(el, "CharHeight", None),
                    "char_color": prop(el, "CharColor", None),
                    "portions": portions,
                }
            )
            idx += 1

    # Also walk every page 1..page_count via ViewCursor to record exact page_style per page
    page_count = None
    try:
        if ctrl is not None:
            page_count = int(getattr(ctrl, "PageCount", 0) or prop(ctrl, "PageCount", 0) or 0) or None
    except Exception:
        pass
    if page_count is None:
        try:
            pc = prop(doc, "PageCount", None)
            if pc is not None:
                page_count = int(pc)
        except Exception:
            pass

    if vc is not None and page_count:
        try:
            for pnum in range(1, page_count + 1):
                if vc.jumpToPage(pnum):
                    psn = str(prop(vc, "PageStyleName", "") or "")
                    if psn:
                        page_styles_by_page[str(pnum)] = psn
                        used_page_styles.add(psn)
        except Exception:
            pass
        try:
            if saved_vc_start is not None:
                vc.gotoRange(saved_vc_start, False)
        except Exception:
            pass

    # Page styles
    page_styles = {}
    try:
        ps_fam = doc.getStyleFamilies().getByName("PageStyles")
        names_to_check = set(["Standard", "First Page"]) | used_page_styles

        def _scan_footer_obj(ft_obj):
            if ft_obj is None:
                return "", False, None, None
            txt = ft_obj.getString()
            has_pg = False
            pg_off = None
            pg_ntype = None
            fe = ft_obj.createEnumeration()
            while fe.hasMoreElements():
                fp = fe.nextElement()
                if fp.supportsService("com.sun.star.text.Paragraph"):
                    fpe = fp.createEnumeration()
                    while fpe.hasMoreElements():
                        fpt = fpe.nextElement()
                        if str(prop(fpt, "TextPortionType", "")) == "TextField":
                            tf = prop(fpt, "TextField", None)
                            if tf is not None and tf.supportsService(
                                "com.sun.star.text.TextField.PageNumber"
                            ):
                                has_pg = True
                                try:
                                    off_v = prop(tf, "Offset", 0)
                                    pg_off = int(off_v) if off_v is not None else 0
                                except Exception:
                                    pg_off = 0
                                try:
                                    nt_v = prop(tf, "NumberingType", None)
                                    pg_ntype = int(nt_v) if nt_v is not None else None
                                except Exception:
                                    pg_ntype = None
            return txt, has_pg, pg_off, pg_ntype

        for n in ps_fam.getElementNames():
            st = ps_fam.getByName(n)
            if n in names_to_check or prop(st, "IsInUse", False):
                hdr_on = bool(prop(st, "HeaderIsOn", False))
                ftr_on = bool(prop(st, "FooterIsOn", False))
                hdr_text = ""
                hdr_text_first = ""
                hdr_text_left = ""
                ftr_text = ""
                ftr_has_pg = False
                ftr_pg_off = None
                ftr_pg_ntype = None
                ftr_text_first = ""
                ftr_has_pg_first = False
                ftr_pg_off_first = None
                ftr_text_left = ""
                ftr_has_pg_left = False
                ftr_pg_off_left = None
                if hdr_on:
                    ht = prop(st, "HeaderText", None)
                    if ht is not None:
                        hdr_text = ht.getString()
                    htf = prop(st, "HeaderTextFirst", None)
                    if htf is not None:
                        hdr_text_first = htf.getString()
                    htl = prop(st, "HeaderTextLeft", None)
                    if htl is not None:
                        hdr_text_left = htl.getString()
                if ftr_on:
                    ftr_text, ftr_has_pg, ftr_pg_off, ftr_pg_ntype = _scan_footer_obj(
                        prop(st, "FooterText", None)
                    )
                    ftr_text_first, ftr_has_pg_first, ftr_pg_off_first, _ = _scan_footer_obj(
                        prop(st, "FooterTextFirst", None)
                    )
                    ftr_text_left, ftr_has_pg_left, ftr_pg_off_left, _ = _scan_footer_obj(
                        prop(st, "FooterTextLeft", None)
                    )
                ps_ntype = prop(st, "NumberingType", None)
                page_styles[str(n)] = {
                    "in_use": bool(prop(st, "IsInUse", False)),
                    "header_is_on": hdr_on,
                    "header_text": hdr_text,
                    "header_text_first": hdr_text_first,
                    "header_text_left": hdr_text_left,
                    "header_is_shared": bool(prop(st, "HeaderIsShared", True)),
                    "first_is_shared": bool(prop(st, "FirstIsShared", True)),
                    "footer_is_on": ftr_on,
                    "footer_is_shared": bool(prop(st, "FooterIsShared", True)),
                    "footer_text": ftr_text,
                    "footer_has_page_number_field": ftr_has_pg,
                    "footer_page_number_offset": ftr_pg_off,
                    "footer_page_number_type": ftr_pg_ntype,
                    "footer_text_first": ftr_text_first,
                    "footer_has_page_number_field_first": ftr_has_pg_first,
                    "footer_page_number_offset_first": ftr_pg_off_first,
                    "footer_text_left": ftr_text_left,
                    "footer_has_page_number_field_left": ftr_has_pg_left,
                    "footer_page_number_offset_left": ftr_pg_off_left,
                    "page_style_numbering_type": int(ps_ntype) if ps_ntype is not None else None,
                    "follow_style": str(prop(st, "FollowStyle", "") or ""),
                }
    except Exception as e:
        page_styles["_error"] = str(e)

    # Redlines (Track Changes)
    redlines = []
    try:
        re_enum = doc.getRedlines().createEnumeration()
        while re_enum.hasMoreElements():
            rl = re_enum.nextElement()
            rtext = ""
            rpara = ""
            try:
                rt = prop(rl, "RedlineText", None)
                if rt is not None:
                    rtext = rt.getString()
            except Exception:
                pass
            try:
                rstart = prop(rl, "RedlineStart", None)
                rend = prop(rl, "RedlineEnd", None)
                if not rtext and rstart is not None and rend is not None:
                    c = text.createTextCursorByRange(rstart)
                    c.gotoRange(rend, True)
                    rtext = c.getString()
                if rstart is not None:
                    cp = text.createTextCursorByRange(rstart)
                    cp.gotoStartOfParagraph(False)
                    cp.gotoEndOfParagraph(True)
                    rpara = cp.getString()
            except Exception:
                pass
            redlines.append(
                {
                    "type": str(prop(rl, "RedlineType", "")),
                    "author": str(prop(rl, "RedlineAuthor", "")),
                    "text": rtext,
                    "paragraph_text": rpara,
                }
            )
    except Exception:
        pass

    # Comments (Annotations)
    comments = []
    try:
        fe = doc.getTextFields().createEnumeration()
        while fe.hasMoreElements():
            f = fe.nextElement()
            if f.supportsService("com.sun.star.text.TextField.Annotation"):
                anchor_txt = ""
                anchor_para = ""
                try:
                    anc = f.getAnchor()
                    anchor_txt = anc.getString()
                    cp = text.createTextCursorByRange(anc.getStart())
                    cp.gotoStartOfParagraph(False)
                    cp.gotoEndOfParagraph(True)
                    anchor_para = cp.getString()
                except Exception:
                    pass
                comments.append(
                    {
                        "content": str(prop(f, "Content", "")),
                        "author": str(prop(f, "Author", "")),
                        "anchor_text": anchor_txt,
                        "anchor_paragraph": anchor_para,
                    }
                )
    except Exception:
        pass

    # Footnotes (with exact offset within anchor paragraph)
    footnotes = []
    try:
        fns = doc.getFootnotes()
        for i in range(fns.getCount()):
            fn = fns.getByIndex(i)
            anchor_para = ""
            prefix_text = ""
            suffix_text = ""
            try:
                anc = fn.getAnchor()
                c_all = text.createTextCursorByRange(anc)
                c_all.gotoStartOfParagraph(False)
                c_all.gotoEndOfParagraph(True)
                anchor_para = c_all.getString()

                c_pre = text.createTextCursorByRange(anc.getStart())
                c_pre.gotoStartOfParagraph(True)
                prefix_text = c_pre.getString()

                c_suf = text.createTextCursorByRange(anc.getEnd())
                c_suf.gotoEndOfParagraph(True)
                suffix_text = c_suf.getString()
            except Exception:
                pass
            footnotes.append(
                {
                    "label": str(fn.getLabel()),
                    "text": fn.getString(),
                    "anchor_paragraph": anchor_para,
                    "prefix_text": prefix_text,
                    "suffix_text": suffix_text,
                    "at_paragraph_end": (suffix_text.strip() == ""),
                }
            )
    except Exception:
        pass

    # Document Indexes (TOC)
    indexes = []
    try:
        idxs = doc.getDocumentIndexes()
        for i in range(idxs.getCount()):
            ix = idxs.getByIndex(i)
            ix_text = ""
            ix_para_before = ""
            try:
                anc = ix.getAnchor()
                ix_text = anc.getString()
                cp = text.createTextCursorByRange(anc.getStart())
                if cp.goLeft(1, False):
                    cp.gotoStartOfParagraph(False)
                    cp.gotoEndOfParagraph(True)
                    ix_para_before = cp.getString()
            except Exception:
                pass
            indexes.append(
                {
                    "service": str(ix.getServiceName()),
                    "title": str(prop(ix, "Title", "")),
                    "level": int(prop(ix, "Level", 0) or 0),
                    "text": ix_text,
                    "para_before": ix_para_before,
                }
            )
    except Exception:
        pass

    word_count = None
    try:
        word_count = int(prop(doc, "WordCount", -1))
    except Exception:
        pass

    return {
        "url": url,
        "runtime_uid": runtime_uid,
        "modified": bool(doc.isModified()),
        "record_changes": bool(prop(doc, "RecordChanges", False)),
        "body_text": body_text,
        "paragraph_count": len(paras),
        "paragraphs": paras,
        "page_styles": page_styles,
        "page_styles_by_page": page_styles_by_page,
        "redlines": redlines,
        "comments": comments,
        "footnotes": footnotes,
        "indexes": indexes,
        "page_count": page_count,
        "word_count": word_count,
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
            if comp.supportsService("com.sun.star.text.TextDocument"):
                out["documents"].append(read_writer_doc(comp))
        out["ok"] = True
    except Exception as e:
        out["error"] = str(e)
        out["traceback"] = traceback.format_exc()
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)


g_exportedScripts = (run,)
