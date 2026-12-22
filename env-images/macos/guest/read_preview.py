import hashlib, json, os, subprocess, sys
from pathlib import Path

cfg = json.load(sys.stdin)
pdf_paths = [Path(os.path.expanduser(p)) for p in cfg.get("pdf_paths", [])]
extra_files = [Path(os.path.expanduser(p)) for p in cfg.get("extra_files", [])]
check_graphics = bool(cfg.get("check_graphics", False))
errors = []


def inspect_pdf_detailed(p: Path):
    if not p.exists():
        return {"exists": False}
    raw = p.read_bytes()
    info = {
        "exists": True,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "is_pdf_header": raw.startswith(b"%PDF-"),
        "page_count": 0,
        "pages": [],
        "has_vector_or_image_graphics": False,
    }
    try:
        import Quartz
        from Foundation import NSURL

        doc = Quartz.PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(p)))
        if doc is None:
            errors.append(f"PDFDocument returned None ({p})")
            return info
        pc = int(doc.pageCount())
        info["page_count"] = pc
        any_gfx = False
        for i in range(pc):
            pg = doc.pageAtIndex_(i)
            mb = pg.boundsForBox_(Quartz.kPDFDisplayBoxMediaBox)
            cb = pg.boundsForBox_(Quartz.kPDFDisplayBoxCropBox)
            annots_out = []
            for a in list(pg.annotations() or []):
                b = a.bounds()
                st = str(a.type() or "")
                contents = str(a.contents() or "")
                fn = ""
                fv = ""
                if st.lstrip("/") == "Widget":
                    try:
                        fn = str(a.fieldName() or "")
                        fv = str(a.widgetStringValue() or "")
                    except Exception as e:
                        errors.append(f"Widget field read error ({p} p{i + 1}): {e}")
                is_yellow = False
                color_rgb = None
                try:
                    col = a.color()
                    if col is not None:
                        rgb = col.colorUsingColorSpaceName_("NSCalibratedRGBColorSpace")
                        if rgb is not None:
                            r, g, bl = (
                                float(rgb.redComponent()),
                                float(rgb.greenComponent()),
                                float(rgb.blueComponent()),
                            )
                            color_rgb = [round(r, 3), round(g, 3), round(bl, 3)]
                            is_yellow = r >= 0.7 and g >= 0.6 and bl <= 0.4
                except Exception as e:
                    errors.append(f"Annotation color read error ({p} p{i + 1}): {e}")
                sel_txt = ""
                if st.lstrip("/") == "Highlight":
                    try:
                        sel = pg.selectionForRect_(b)
                        if sel is None:
                            raise ValueError("Highlight selection returned None")
                        if sel is not None:
                            sel_txt = str(sel.string() or "")
                    except Exception as e:
                        errors.append(f"Highlight selection read error ({p} p{i + 1}): {e}")
                annots_out.append(
                    {
                        "subtype": st,
                        "contents": contents,
                        "field_name": fn,
                        "field_value": fv,
                        "is_yellow": is_yellow,
                        "color_rgb": color_rgb,
                        "selected_text": sel_txt,
                        "bounds": {
                            "x": float(b.origin.x),
                            "y": float(b.origin.y),
                            "w": float(b.size.width),
                            "h": float(b.size.height),
                        },
                    }
                )
            page_has_gfx = False
            raster = {}
            if check_graphics:
                try:
                    w, h = 640, max(1, round(640 * mb.size.height / mb.size.width))
                    cs = Quartz.CGColorSpaceCreateDeviceRGB()
                    ctx = Quartz.CGBitmapContextCreate(
                        None, w, h, 8, w * 4, cs, Quartz.kCGImageAlphaPremultipliedLast
                    )
                    if ctx is None:
                        raise ValueError("Bitmap context returned None")
                    if ctx is not None:
                        Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
                        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, w, h))
                        Quartz.CGContextScaleCTM(ctx, w / mb.size.width, h / mb.size.height)
                        pg.drawWithBox_toContext_(Quartz.kPDFDisplayBoxMediaBox, ctx)
                        data_ptr = Quartz.CGBitmapContextGetData(ctx)
                        if data_ptr is None:
                            raise ValueError("Bitmap data returned None")
                        if data_ptr is not None:
                            buf = bytes(data_ptr.as_buffer(w * h * 4))
                            raster = {
                                "width": w,
                                "height": h,
                                "rgb24_hex": bytes(v for j, v in enumerate(buf) if j % 4 != 3).hex(),
                            }
                            colored = 0
                            for idx in range(0, len(buf), 16):
                                r, g, bl = buf[idx], buf[idx + 1], buf[idx + 2]
                                if max(r, g, bl) - min(r, g, bl) > 25:
                                    colored += 1
                            if colored >= 20:
                                page_has_gfx = True
                                any_gfx = True
                except Exception as e:
                    errors.append(f"Graphics render error ({p} p{i + 1}): {e}")
            visible_txt = str(pg.string() or "")
            mb_txt = visible_txt
            if (cb.origin.x, cb.origin.y, cb.size.width, cb.size.height) != (
                mb.origin.x,
                mb.origin.y,
                mb.size.width,
                mb.size.height,
            ):
                try:
                    tmp_doc = Quartz.PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(p)))
                    if tmp_doc is None or i >= int(tmp_doc.pageCount()):
                        raise ValueError("MediaBox PDF reload failed")
                    if tmp_doc is not None and i < int(tmp_doc.pageCount()):
                        tpg = tmp_doc.pageAtIndex_(i)
                        if tpg is None:
                            raise ValueError("MediaBox page returned None")
                        tpg.setBounds_forBox_(mb, Quartz.kPDFDisplayBoxCropBox)
                        rep = tmp_doc.dataRepresentation()
                        if rep is None:
                            raise ValueError("PDF dataRepresentation returned None")
                        if rep is not None:
                            reloaded = Quartz.PDFDocument.alloc().initWithData_(rep)
                            if reloaded is None or i >= int(reloaded.pageCount()):
                                raise ValueError("MediaBox data reload failed")
                            if reloaded is not None and i < int(reloaded.pageCount()):
                                mb_txt = str(reloaded.pageAtIndex_(i).string() or "")
                except Exception as e:
                    errors.append(f"MediaBox text read error ({p} p{i + 1}): {e}")
            info["pages"].append(
                {
                    "index": i,
                    "text": visible_txt,
                    "mediabox_text": mb_txt,
                    "rotation": int(pg.rotation()),
                    "media_box": {
                        "x": float(mb.origin.x),
                        "y": float(mb.origin.y),
                        "w": float(mb.size.width),
                        "h": float(mb.size.height),
                    },
                    "crop_box": {
                        "x": float(cb.origin.x),
                        "y": float(cb.origin.y),
                        "w": float(cb.size.width),
                        "h": float(cb.size.height),
                    },
                    "annotations_count": len(annots_out),
                    "annotations": annots_out,
                    "has_color_graphics": page_has_gfx,
                    "raster": raster,
                }
            )
        info["has_vector_or_image_graphics"] = any_gfx
    except Exception as e:
        errors.append(f"PDF probe error ({p}): {e}")
    return info


pdfs = {str(p): inspect_pdf_detailed(p) for p in pdf_paths}
ef = {}
for p in extra_files:
    try:
        if p.exists() and p.is_file():
            raw = p.read_bytes()
            ef[str(p)] = {"exists": True, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        else:
            ef[str(p)] = {"exists": False}
    except Exception as e:
        errors.append(f"Extra file read error ({p}): {e}")
        ef[str(p)] = {"exists": False}

desktop_files = []
desktop_dir = Path.home() / "Desktop"
if desktop_dir.exists():
    try:
        for p in sorted(desktop_dir.iterdir()):
            if p.name == ".DS_Store" or p.name.startswith("._"):
                continue
            desktop_files.append(p.name)
    except Exception as e:
        errors.append(f"Desktop scan error: {e}")

clip = ""
if cfg.get("check_clipboard"):
    r = subprocess.run(["pbpaste"], capture_output=True, text=True)
    if r.returncode != 0:
        errors.append(f"pbpaste failed rc={r.returncode}: {r.stderr.strip()}")
    else:
        clip = r.stdout

pg = subprocess.run(["pgrep", "-x", "Preview"], capture_output=True, text=True)
if pg.returncode not in (0, 1):
    errors.append(f"pgrep Preview failed rc={pg.returncode}: {pg.stderr.strip()}")
prev_running = pg.returncode == 0

prev_windows = []
try:
    import Quartz

    raw_wins = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
    )
    for w in raw_wins or []:
        if str(w.get("kCGWindowOwnerName") or "") == "Preview":
            nm = str(w.get("kCGWindowName") or "")
            if nm:
                prev_windows.append(nm)
except Exception as e:
    errors.append(f"Preview window enum error: {e}")

print(
    json.dumps(
        {
            "app": "preview",
            "collect_ok": len(errors) == 0,
            "collect_errors": errors,
            "preview": {"running": prev_running, "windows": prev_windows},
            "pdfs": pdfs,
            "extra_files": ef,
            "desktop_files": desktop_files,
            "clipboard": clip,
        },
        ensure_ascii=False,
    )
)
