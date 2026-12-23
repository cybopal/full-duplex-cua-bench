"""Read-only bounded guest filesystem collection for Batch 3."""

import base64, hashlib, json, os, stat, subprocess, zipfile, io, time
from pathlib import Path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def image_info(path):
    import Quartz as Q
    from Foundation import NSURL

    src = Q.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    if src is None:
        raise ValueError("Image decoder could not open " + str(path))
    im = Q.CGImageSourceCreateImageAtIndex(src, 0, None)
    if im is None:
        raise ValueError("Image decoder failed")
    w, h = Q.CGImageGetWidth(im), Q.CGImageGetHeight(im)
    ctx = Q.CGBitmapContextCreate(
        None, 30, 20, 8, 120, Q.CGColorSpaceCreateDeviceRGB(), Q.kCGImageAlphaPremultipliedLast
    )
    Q.CGContextDrawImage(ctx, Q.CGRectMake(0, 0, 30, 20), im)
    raw = bytes(Q.CGBitmapContextGetData(ctx).as_buffer(2400))
    return dict(width=w, height=h, samples=list(raw), format=str(Q.CGImageSourceGetType(src)))


def pdf_info(path):
    from Foundation import NSURL
    from Quartz import PDFDocument

    doc = PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(path)))
    if doc is None or doc.isLocked():
        raise ValueError("Invalid/locked PDF")
    result = []
    for i in range(doc.pageCount()):
        page = doc.pageAtIndex_(i)
        rect = page.boundsForBox_(0)
        result.append(
            dict(text=str(page.string() or ""), width=float(rect.size.width), height=float(rect.size.height))
        )
    return result


def alias_target(path):
    from Foundation import (
        NSURL,
        NSURLIsAliasFileKey,
        NSURLBookmarkResolutionWithoutUI,
        NSURLBookmarkResolutionWithoutMounting,
    )

    url = NSURL.fileURLWithPath_(str(path))
    values, error = url.resourceValuesForKeys_error_([NSURLIsAliasFileKey], None)
    if values is None:
        raise ValueError(str(error))
    if not values[NSURLIsAliasFileKey]:
        return None
    target, error = NSURL.URLByResolvingAliasFileAtURL_options_error_(
        url, NSURLBookmarkResolutionWithoutUI | NSURLBookmarkResolutionWithoutMounting, None
    )
    if target is None:
        raise ValueError("Unresolved alias: " + str(error))
    return str(target.path())


def zip_members(raw):
    """Decode native unflagged UTF-8 names, with strict legacy CP437 fallback.
    Read payloads by ZipInfo, preserving CRC and local/central name validation.
    No Unicode normalization, case folding or expected-name substitution.
    """
    members = {}
    seen = set()
    total = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for entry in z.infolist():
            total += entry.file_size
            if total > 64 * 1024 * 1024 or len(seen) > 500:
                raise ValueError("Archive inventory too large")
            name = entry.orig_filename
            if not entry.flag_bits & 0x800:
                try:
                    name = name.encode("cp437").decode("utf-8")
                except UnicodeDecodeError:
                    pass
            if "\x00" in name or name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("Unsafe archive member")
            key = name.rstrip("/")
            if key in seen:
                raise ValueError("Duplicate archive member")
            seen.add(key)
            if (
                name.startswith("__MACOSX/")
                or Path(name).name.startswith("._")
                or Path(name).name == ".DS_Store"
            ):
                continue
            if entry.is_dir():
                members[key] = dict(type="dir")
            else:
                members[key] = dict(type="file", sha256=digest(z.read(entry)))
    return members


def read_files(roots, aliases=()):
    files = {}

    def inspect(p):
        if p.name == "token" or p.name.startswith(("codex-home", "codex_home")):
            raise ValueError("Forbidden fixture path")
        st = p.lstat()
        kind = "link" if p.is_symlink() else "dir" if p.is_dir() else "file"
        v = dict(
            type=kind,
            ino=st.st_ino,
            dev=st.st_dev,
            mode=stat.S_IMODE(st.st_mode),
            locked=bool(getattr(st, "st_flags", 0) & stat.UF_IMMUTABLE),
        )
        import plistlib

        tags = subprocess.run(
            ["/usr/bin/xattr", "-px", "com.apple.metadata:_kMDItemUserTags", str(p)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if tags.returncode:
            if "No such xattr" not in tags.stderr:
                raise RuntimeError("Tag collection failed: " + tags.stderr)
            v["tags"] = []
        else:
            v["tags"] = sorted(plistlib.loads(bytes.fromhex("".join(tags.stdout.split()))))
        if kind == "file":
            if st.st_size > 16 * 1024 * 1024:
                raise ValueError("Fixture file exceeds collection limit: " + str(p))
            raw = p.read_bytes()
            v.update(sha256=digest(raw), data=base64.b64encode(raw).decode())
            if p.suffix.lower() == ".wav":
                import wave

                with wave.open(io.BytesIO(raw), "rb") as wav:
                    v["audio"] = dict(
                        pcm_sha256=digest(wav.readframes(wav.getnframes())),
                        channels=wav.getnchannels(),
                        sample_width=wav.getsampwidth(),
                        sample_rate=wav.getframerate(),
                        frames=wav.getnframes(),
                    )
            if p.suffix.lower() == ".zip":
                v["members"] = zip_members(raw)
            if p.suffix.lower() in (".png", ".jpg", ".jpeg"):
                v["image"] = image_info(p)
            if p.suffix.lower() == ".pdf":
                v["pdf"] = pdf_info(p)
            if str(p) in aliases:
                v["alias_target"] = alias_target(p)
        elif kind == "link":
            v["target"] = os.readlink(p)
        files[str(p)] = v

    for raw in roots:
        p = Path(raw).expanduser()
        if not p.exists() and not p.is_symlink():
            continue
        inspect(p)
        if p.is_dir() and not p.is_symlink():
            for dp, dirs, names in os.walk(p, followlinks=False):
                dirs[:] = [d for d in dirs if d not in [".git", ".DS_Store"]]
                for n in sorted(dirs + names):
                    if n == ".DS_Store" or n.startswith(("._", ".~lock.")):
                        continue
                    inspect(Path(dp) / n)
        if len(files) > 500:
            raise ValueError("Fixture inventory too large")
    return files


class WindowAXError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__("Window AX read failed: " + str(code))


def collect_files(cfg):
    app = cfg["app"]
    native = None
    if app == "music":
        from .music import music_read

        native = music_read()
    roots = list(cfg["roots"])
    if native and app == "music":
        from .extended import track_file

        roots += [str(track_file(x["location"])) for x in native["tracks"]]
    from AppKit import NSRunningApplication

    bundles = {
        "finder": "com.apple.finder",
        "writer": "org.libreoffice.script",
        "calc": "org.libreoffice.script",
        "impress": "org.libreoffice.script",
        "code": "com.microsoft.VSCode",
        "preview": "com.apple.Preview",
        "calendar": "com.apple.iCal",
        "reminders": "com.apple.reminders",
        "music": "com.apple.Music",
    }
    applications = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundles[app])
    running = bool(applications)
    windows = []
    from ApplicationServices import (
        AXUIElementCreateApplication,
        AXUIElementCopyAttributeValue,
        kAXWindowsAttribute,
        kAXTitleAttribute,
    )

    def read(element, attribute):
        for attempt in range(5):
            error, value = AXUIElementCopyAttributeValue(element, attribute, None)
            if error != -25204 or attempt == 4:
                break
            time.sleep(0.3)
        if attribute == kAXTitleAttribute and error in (-25205, -25212):
            return ""
        if attribute == kAXWindowsAttribute and error == -25212:
            return []
        if error:
            raise WindowAXError(error)
        return value

    for application in applications:
        element = AXUIElementCreateApplication(application.processIdentifier())
        for window in read(element, kAXWindowsAttribute):
            windows.append(str(read(window, kAXTitleAttribute) or ""))
    return dict(
        files=read_files(roots, cfg.get("aliases", [])), native=native, running=running, windows=windows
    )


def wait_window(app, title, seconds=20):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            state = collect_files(dict(app=app, roots=[]))
        except WindowAXError as e:
            if e.code not in (-25204, -25202):
                raise
            time.sleep(0.2)
            continue
        if state["running"] and any(title in w for w in state["windows"]):
            return
        time.sleep(0.2)
    raise TimeoutError("Target application window not ready: " + title)
