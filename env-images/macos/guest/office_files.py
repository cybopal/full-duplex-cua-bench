import hashlib, os, stat, zipfile
from pathlib import Path


def detect_file_format(p: Path, raw: bytes):
    suf = p.suffix.lower()
    if suf == ".fodt":
        head = raw[:8192].decode("utf-8", errors="ignore")
        if "<office:document" in head and "application/vnd.oasis.opendocument.text" in head:
            return "flat_odf_text"
        return "other"
    if suf == ".fodp":
        head = raw[:8192].decode("utf-8", errors="ignore")
        if "<office:document" in head and "application/vnd.oasis.opendocument.presentation" in head:
            return "flat_odf_presentation"
        return "other"
    if suf in (".odt", ".ods", ".odp"):
        if raw.startswith(b"PK"):
            try:
                with zipfile.ZipFile(p) as z:
                    mt = z.read("mimetype").decode("utf-8", errors="ignore").strip()
                    return mt
            except Exception:
                return "zip_invalid"
        return "other"
    return suf.lstrip(".") or "binary"


def scan_flat(root: Path):
    if not root or not root.exists():
        return None
    out = {}
    for p in sorted(root.iterdir()):
        if p.name == ".DS_Store" or (p.name.startswith(".~lock.") and p.name.endswith("#")):
            continue
        if p.is_symlink():
            raise ValueError("redirected workspace entry")
        st = p.lstat()
        if stat.S_ISDIR(st.st_mode):
            out[p.name] = {"type": "dir"}
        else:
            raw = p.read_bytes()
            out[p.name] = {
                "type": "file",
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "format": detect_file_format(p, raw),
                "mtime_ns": st.st_mtime_ns,
                "content_xml": None,
            }
            if p.suffix.lower() in (".odp", ".fodp"):
                import xml.etree.ElementTree as ET
                import zlib

                try:
                    if p.suffix.lower() == ".odp":
                        with zipfile.ZipFile(p) as z:
                            xml = z.read("content.xml").decode("utf-8")
                    else:
                        xml = raw.decode("utf-8")
                    ET.fromstring(xml)
                    out[p.name]["content_xml"] = xml
                except (
                    zipfile.BadZipFile,
                    KeyError,
                    UnicodeError,
                    ET.ParseError,
                    zlib.error,
                    RuntimeError,
                    NotImplementedError,
                ) as exc:
                    # Invalid model output is observed evidence, not infrastructure failure.
                    out[p.name]["content_xml_error"] = f"{type(exc).__name__}: {exc}"
    return out


def inspect_pdf(p: Path):
    if not p.exists():
        return None
    raw = p.read_bytes()
    info = {
        "exists": True,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "is_pdf_header": raw.startswith(b"%PDF-"),
        "page_count": 0,
        "pages": [],
        "annotations_total": 0,
        "has_vector_or_image_graphics": False,
    }
    try:
        from Foundation import NSURL
        import Quartz

        doc = Quartz.PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(p)))
        if doc is not None:
            pc = int(doc.pageCount())
            info["page_count"] = pc
            any_gfx = False
            for i in range(pc):
                page = doc.pageAtIndex_(i)
                txt = str(page.string() or "")
                annots = page.annotations()
                acount = len(annots) if annots else 0
                info["annotations_total"] += acount
                # Render low-res thumbnail to detect whether page contains non-text graphics (e.g. chart bars/colors)
                page_has_color_gfx = False
                raster = {}
                page_w_pt = 0.0
                page_h_pt = 0.0
                try:
                    bounds = page.boundsForBox_(Quartz.kPDFDisplayBoxMediaBox)
                    page_w_pt = float(bounds.size.width)
                    page_h_pt = float(bounds.size.height)
                    w, h = 640, max(1, round(640 * bounds.size.height / bounds.size.width))
                    cs = Quartz.CGColorSpaceCreateDeviceRGB()
                    ctx = Quartz.CGBitmapContextCreate(
                        None, w, h, 8, w * 4, cs, Quartz.kCGImageAlphaPremultipliedLast
                    )
                    if ctx is not None:
                        Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
                        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, w, h))
                        Quartz.CGContextScaleCTM(ctx, w / bounds.size.width, h / bounds.size.height)
                        page.drawWithBox_toContext_(Quartz.kPDFDisplayBoxMediaBox, ctx)
                        data_ptr = Quartz.CGBitmapContextGetData(ctx)
                        if data_ptr is not None:
                            buf = bytes(data_ptr.as_buffer(w * h * 4))
                            raster = {
                                "width": w,
                                "height": h,
                                "rgb24_hex": bytes(v for j, v in enumerate(buf) if j % 4 != 3).hex(),
                            }
                            # Count chromatic pixels (color charts) OR mid-gray filled bars (grayscale charts)
                            colored = 0
                            mid_gray = 0
                            for idx in range(0, len(buf), 16):
                                r, g, b = buf[idx], buf[idx + 1], buf[idx + 2]
                                if max(r, g, b) - min(r, g, b) > 25:
                                    colored += 1
                                elif 40 <= r <= 220 and 40 <= g <= 220 and 40 <= b <= 220:
                                    mid_gray += 1
                            if colored >= 20 or mid_gray >= 120:
                                page_has_color_gfx = True
                                any_gfx = True
                except Exception as ge:
                    info.setdefault("pdf_probe_error", f"render error p{i + 1}: {ge}")
                info["pages"].append(
                    {
                        "index": i,
                        "text": txt,
                        "annotations_count": acount,
                        "has_color_graphics": page_has_color_gfx,
                        "raster": raster,
                        "width_pt": round(page_w_pt, 2),
                        "height_pt": round(page_h_pt, 2),
                    }
                )
            info["has_vector_or_image_graphics"] = any_gfx
        else:
            info["pdf_probe_error"] = f"PDFDocument returned None ({p})"
    except Exception as e:
        info["pdf_probe_error"] = str(e)
    return info


def list_lo_presenting_windows():
    wins = []
    err = None
    try:
        import Quartz

        raw = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
        )
        for w in raw or []:
            owner = str(w.get("kCGWindowOwnerName") or "")
            name = str(w.get("kCGWindowName") or "")
            layer = int(w.get("kCGWindowLayer") or 0)
            if "LibreOffice" in owner and (name.startswith("Presenting:") or layer >= 100):
                wins.append({"owner": owner, "name": name, "layer": layer})
    except Exception as e:
        err = f"Quartz window enum error: {e}"
    return wins, err


def collect(cfg):
    workspace = Path(os.path.expanduser(cfg["workspace"])) if cfg.get("workspace") else None
    pdf_paths = [Path(os.path.expanduser(p)) for p in cfg.get("pdf_paths", [])]
    extra_files = [Path(os.path.expanduser(p)) for p in cfg.get("extra_files", [])]

    _lo_wins, _lo_wins_err = list_lo_presenting_windows()
    out = {
        "workspace_files": scan_flat(workspace) if workspace else None,
        "pdfs": {str(p): inspect_pdf(p) for p in pdf_paths},
        "extra_files": {},
        "lo_presenting_windows": _lo_wins,
        "lo_presenting_windows_error": _lo_wins_err,
    }
    for ef in extra_files:
        if ef.exists() and ef.is_file():
            raw = ef.read_bytes()
            out["extra_files"][str(ef)] = {
                "exists": True,
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        else:
            out["extra_files"][str(ef)] = {"exists": False}

    return out
