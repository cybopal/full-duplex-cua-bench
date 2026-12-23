"""Read-only LibreOffice macro executed by the running application."""

import hashlib, json, os, traceback

OUT_PATH = None
RENDER_SLIDES = False

property_errors = []


def prop(obj, name, default=None, required=True):
    try:
        return obj.getPropertyValue(name)
    except Exception:
        try:
            return getattr(obj, name)
        except Exception as exc:
            if required:
                property_errors.append(f"required property {name}: {exc}")
            return default


def walk_anim_node(node, out_list, errors, inherited_node_type="", inherited_preset=None, node_path="0"):
    if node is None:
        return
    try:
        ud = prop(node, "UserData", ()) or ()
        ud_map = {str(nv.Name): str(nv.Value) for nv in ud if hasattr(nv, "Name")}
        inherited_preset = inherited_preset or {}
        preset_id = ud_map.get("preset-id", "")
        preset_class = ud_map.get("preset-class", "")
        effective_preset = {
            "preset_id": preset_id or inherited_preset.get("preset_id", ""),
            "preset_class": preset_class or inherited_preset.get("preset_class", ""),
        }
        node_type = ud_map.get("node-type", "") or inherited_node_type
        begin_val = prop(node, "Begin", None)
        begin_str = "" if begin_val is None else str(begin_val)
        target = prop(node, "Target", None, required=False)
        t_name = ""
        t_type = ""
        if target is not None:
            try:
                t_name = str(target.getName() or "")
            except Exception as exc:
                if not hasattr(target, "Shape"):
                    errors.append(f"Animation target read error: {exc}")
            try:
                t_type = str(target.getShapeType() or "")
            except Exception as exc:
                if not hasattr(target, "Shape"):
                    errors.append(f"Animation target read error: {exc}")
            if not t_type and hasattr(target, "Shape"):
                try:
                    t_name = str(target.Shape.getName() or "")
                    t_type = str(target.Shape.getShapeType() or "")
                except Exception as exc:
                    errors.append(f"Animation paragraph target read error: {exc}")
        if preset_id or t_type:
            is_fade = ("fade" in preset_id.lower()) or (
                str(prop(node, "Transition", "", required=False)) == "37"
            )
            out_list.append(
                {
                    "node_path": node_path,
                    "effective_preset": effective_preset,
                    "preset_id": preset_id,
                    "preset_class": preset_class,
                    "node_type": node_type,
                    "begin": begin_str,
                    "target_shape_name": t_name,
                    "target_shape_type": t_type,
                    "is_fade": is_fade,
                }
            )
        if hasattr(node, "createEnumeration"):
            en = node.createEnumeration()
            child_index = 0
            while en.hasMoreElements():
                walk_anim_node(
                    en.nextElement(),
                    out_list,
                    errors,
                    node_type,
                    effective_preset,
                    node_path + "/" + str(child_index),
                )
                child_index += 1
    except Exception as e:
        errors.append(f"walk_anim_node error: {e}")


def _hash_graphic(gr, ctx, errors):
    try:
        import uno
        from com.sun.star.beans import PropertyValue

        gp = ctx.ServiceManager.createInstanceWithContext("com.sun.star.graphic.GraphicProvider", ctx)
        tmp_path = OUT_PATH + ".png"
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        url = uno.systemPathToFileUrl(tmp_path)
        p1 = PropertyValue()
        p1.Name = "URL"
        p1.Value = url
        p2 = PropertyValue()
        p2.Name = "MimeType"
        p2.Value = "image/png"
        gp.storeGraphic(gr, (p1, p2))
        if os.path.exists(tmp_path):
            raw = open(tmp_path, "rb").read()
            os.remove(tmp_path)
            return hashlib.sha256(raw).hexdigest()
        errors.append("GraphicProvider did not produce PNG")
    except Exception as e:
        errors.append(f"graphic hash error: {e}")
    return ""


def render_slide(pg, ctx, errors):
    import base64, tempfile
    import uno
    from com.sun.star.beans import PropertyValue

    try:
        fd, path = tempfile.mkstemp(prefix="bench-slide-", suffix=".png")
        os.close(fd)
        try:
            export = ctx.ServiceManager.createInstanceWithContext(
                "com.sun.star.drawing.GraphicExportFilter", ctx
            )
            export.setSourceDocument(pg)

            def pv(n, v):
                p = PropertyValue()
                p.Name = n
                p.Value = v
                return p

            opts = (pv("PixelWidth", 640), pv("PixelHeight", round(640 * pg.Height / pg.Width)))
            ok = export.filter(
                (
                    pv("URL", uno.systemPathToFileUrl(path)),
                    pv("MediaType", "image/png"),
                    pv("FilterData", uno.Any("[]com.sun.star.beans.PropertyValue", opts)),
                )
            )
            if not ok:
                raise ValueError("GraphicExportFilter returned false")
            with open(path, "rb") as f:
                return {"png_base64": base64.b64encode(f.read()).decode("ascii")}
        finally:
            os.remove(path)
    except Exception as exc:
        errors.append("Slide render: " + str(exc))
        return {}


def read_impress_doc(doc, ctx, errors):
    url = doc.getURL()
    runtime_uid = str(prop(doc, "RuntimeUID", "", required=False) or "")
    pages = doc.getDrawPages()
    slides = []
    pw0, ph0 = 28000, 15750
    for i in range(pages.getCount()):
        pg = pages.getByIndex(i)
        pw = int(prop(pg, "Width", 28000) or 28000)
        ph = int(prop(pg, "Height", 15750) or 15750)
        if i == 0:
            pw0, ph0 = pw, ph
        title = ""
        bodies = []
        shapes_out = []
        for si in range(pg.getCount()):
            sh = pg.getByIndex(si)
            stype = str(sh.getShapeType() or "")
            sname = str(sh.getName() or "")
            stext = ""
            try:
                stext = str(sh.getString() or "")
            except Exception as exc:
                if "TextShape" in stype or "OutlinerShape" in stype or "SubtitleShape" in stype:
                    errors.append(f"Required shape text read error: {exc}")
            if "TitleTextShape" in stype and not title:
                title = stext
            elif "OutlinerShape" in stype or "SubtitleShape" in stype:
                bodies.append(stext)
            pos = sh.getPosition()
            sz = sh.getSize()
            char_h = float(prop(sh, "CharHeight", 24.0) or 24.0)
            sinfo = {
                "shape_type": stype,
                "name": sname,
                "text": stext,
                "pos": {"x": int(pos.X), "y": int(pos.Y)},
                "size": {"w": int(sz.Width), "h": int(sz.Height)},
                "title": str(prop(sh, "Title", "") or ""),
                "description": str(prop(sh, "Description", "") or ""),
                "rotate_angle": int(prop(sh, "RotateAngle", 0) or 0),
                "char_height_pt": char_h,
                "char_color": prop(sh, "CharColor", None),
                "char_font_name": prop(sh, "CharFontName", None),
                "char_weight": prop(sh, "CharWeight", None),
                "char_posture": str(prop(sh, "CharPosture", None)),
                "fill_color": prop(sh, "FillColor", None),
                "fill_style": str(prop(sh, "FillStyle", None)),
                "line_color": prop(sh, "LineColor", None),
                "line_width": prop(sh, "LineWidth", None),
            }
            if "GraphicObjectShape" in stype:
                try:
                    crop = prop(sh, "GraphicCrop", None)
                    if crop is None:
                        raise ValueError("GraphicCrop returned None")
                    if crop is not None:
                        sinfo["graphic_crop"] = {
                            "top": int(getattr(crop, "Top", 0) or 0),
                            "bottom": int(getattr(crop, "Bottom", 0) or 0),
                            "left": int(getattr(crop, "Left", 0) or 0),
                            "right": int(getattr(crop, "Right", 0) or 0),
                        }
                except Exception as e:
                    errors.append(f"GraphicCrop read error on slide {i}: {e}")
                try:
                    gr = prop(sh, "Graphic", None)
                    if gr is None:
                        raise ValueError("Graphic returned None")
                    if gr is not None:
                        spx = prop(gr, "SizePixel", None)
                        if spx is None:
                            raise ValueError("SizePixel returned None")
                        if spx is not None:
                            sinfo["graphic_size_px"] = {"w": int(spx.Width), "h": int(spx.Height)}
                        sinfo["graphic_mime"] = str(prop(gr, "MimeType", "") or "")
                        sinfo["graphic_sha256"] = _hash_graphic(gr, ctx, errors)
                except Exception as e:
                    errors.append(f"Graphic read error on slide {i}: {e}")
            shapes_out.append(sinfo)

        notes_text = ""
        try:
            np = pg.getNotesPage()
            for ni in range(np.getCount()):
                nsh = np.getByIndex(ni)
                if "NotesShape" in str(nsh.getShapeType() or ""):
                    notes_text = str(nsh.getString() or "")
                    break
        except Exception as e:
            errors.append(f"Notes read error on slide {i}: {e}")

        anims = []
        try:
            walk_anim_node(pg.getAnimationNode(), anims, errors)
        except Exception as e:
            errors.append(f"Animation read error on slide {i}: {e}")

        slides.append(
            {
                "index": i,
                "name": str(pg.getName() or ""),
                "layout": int(prop(pg, "Layout", -1) if prop(pg, "Layout", -1) is not None else -1),
                "visible": bool(prop(pg, "Visible", True)),
                "change": int(prop(pg, "Change", 0) or 0),
                "transition_type": int(prop(pg, "TransitionType", 0) or 0),
                "transition_subtype": int(prop(pg, "TransitionSubtype", 0) or 0),
                "transition_duration": float(prop(pg, "TransitionDuration", 0.0) or 0.0),
                "duration": float(prop(pg, "Duration", 0.0) or 0.0),
                "width_100mm": pw,
                "height_100mm": ph,
                "title": title,
                "bodies": bodies,
                "notes": notes_text,
                "shapes": shapes_out,
                "animations": anims,
                "raster": render_slide(pg, ctx, errors) if RENDER_SLIDES else {},
            }
        )

    pres_info = {
        "is_running": False,
        "first_page": "",
        "is_show_all": False,
        "custom_show": "",
        "current_slide_index": -1,
        "current_slide_title": "",
        "selected_slide_index": -1,
        "selected_slide_title": "",
    }
    try:
        ctrl = doc.getCurrentController()
        if ctrl is not None and hasattr(ctrl, "getCurrentPage"):
            cpg = ctrl.getCurrentPage()
            if cpg is not None:
                cpg_name = str(cpg.getName() or "")
                for sl in slides:
                    if sl["name"] == cpg_name:
                        pres_info["selected_slide_index"] = sl["index"]
                        pres_info["selected_slide_title"] = sl["title"]
                        break
    except Exception as e:
        errors.append(f"CurrentPage read error: {e}")

    try:
        pres = doc.getPresentation()
        pres_info["first_page"] = str(prop(pres, "FirstPage", "") or "")
        pres_info["is_show_all"] = bool(prop(pres, "IsShowAll", False))
        pres_info["custom_show"] = str(prop(pres, "CustomShow", "") or "")
        pres_info["is_running"] = bool(pres.isRunning())
        if pres_info["is_running"]:
            pctrl = pres.getController()
            if pctrl is not None:
                cidx = int(pctrl.getCurrentSlideIndex())
                pres_info["current_slide_index"] = cidx
                if 0 <= cidx < len(slides):
                    pres_info["current_slide_title"] = slides[cidx]["title"]
    except Exception as e:
        pres_info["error"] = str(e)
        errors.append(f"Presentation read error: {e}")

    return {
        "url": url,
        "runtime_uid": runtime_uid,
        "modified": bool(doc.isModified()),
        "page_width_100mm": pw0,
        "page_height_100mm": ph0,
        "presentation": pres_info,
        "slides": slides,
    }


def run(*_args):
    property_errors.clear()
    out = {"ok": False, "documents": [], "errors": property_errors}
    try:
        ctx = XSCRIPTCONTEXT.getComponentContext()
        desk = XSCRIPTCONTEXT.getDesktop()
        active = desk.getCurrentComponent()
        out["active_url"] = active.getURL() if active else None
        enum = desk.getComponents().createEnumeration()
        while enum.hasMoreElements():
            comp = enum.nextElement()
            if comp.supportsService("com.sun.star.presentation.PresentationDocument"):
                out["documents"].append(read_impress_doc(comp, ctx, out["errors"]))
        out["ok"] = len(out["errors"]) == 0
    except Exception as e:
        out["error"] = str(e)
        out["traceback"] = traceback.format_exc()
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)


g_exportedScripts = (run,)
