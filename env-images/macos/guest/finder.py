"""Finder state, including extended attributes, trash and volume contents."""

import hashlib
import os
from pathlib import Path
import plistlib
import stat
import subprocess


def collect(cfg):
    workspace = Path(os.path.expanduser(cfg["workspace"]))
    extra_paths = [Path(os.path.expanduser(p)) for p in cfg.get("extra_paths", [])]
    check_trash = bool(cfg.get("check_trash", False))
    check_quicklook = bool(cfg.get("check_quicklook", False))
    check_volumes = bool(cfg.get("check_volumes", False))
    dmg_path = os.path.expanduser(cfg["dmg_path"]) if cfg.get("dmg_path") else None
    collect_errors = []

    def read_tags(p: Path):
        try:
            res = subprocess.run(
                ["/usr/bin/xattr", "-px", "com.apple.metadata:_kMDItemUserTags", str(p)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return []
            raw = bytes.fromhex("".join(res.stdout.split()))
            arr = plistlib.loads(raw)
            return [str(x).split("\n")[0] for x in arr]
        except Exception:
            return []

    def inspect_entry(p: Path):
        st = p.lstat()
        is_dir = stat.S_ISDIR(st.st_mode)
        is_link = stat.S_ISLNK(st.st_mode)
        info = {
            "type": "symlink" if is_link else ("dir" if is_dir else "file"),
            "size": st.st_size,
            "ino": st.st_ino,
            "dev": st.st_dev,
            "mtime": st.st_mtime,
            "ctime": st.st_ctime,
            "birthtime": getattr(st, "st_birthtime", None),
            "locked": bool(getattr(st, "st_flags", 0) & stat.UF_IMMUTABLE),
            "tags": read_tags(p),
        }
        if not is_dir and not is_link and st.st_size <= 32 * 1024 * 1024:
            raw = p.read_bytes()
            info["sha256"] = hashlib.sha256(raw).hexdigest()
            if p.suffix.lower() == ".pdf":
                info["is_pdf_header"] = raw.startswith(b"%PDF-")
        return info

    def scan_dir(root: Path):
        out = {}
        if not root.exists():
            return None
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            dirnames[:] = sorted(
                [d for d in dirnames if d not in (".DS_Store", ".fseventsd", ".Trashes", ".Spotlight-V100")]
            )
            for d in dirnames:
                p = dp / d
                rel = p.relative_to(root).as_posix()
                out[rel] = inspect_entry(p)
            for f in sorted(filenames):
                if f == ".DS_Store" or f.startswith("._"):
                    continue
                p = dp / f
                rel = p.relative_to(root).as_posix()
                out[rel] = inspect_entry(p)
        return out

    state = {
        "workspace_path": str(workspace),
        "workspace_exists": workspace.exists(),
        "files": scan_dir(workspace),
    }

    if extra_paths:
        state["extra_paths"] = {}
        for ep in extra_paths:
            state["extra_paths"][str(ep)] = inspect_entry(ep) if ep.exists() else None

    if check_trash:
        trash = Path.home() / ".Trash"
        state["trash"] = scan_dir(trash) if trash.exists() else {}

    if check_quicklook:
        ql_info = {"qlmanage_procs": [], "ql_ui_service_procs": [], "osascript_out": ""}
        try:
            ps = subprocess.run(
                ["/bin/ps", "-ax", "-o", "pid=,command="], capture_output=True, text=True, timeout=5
            )
            for line in ps.stdout.splitlines():
                if "qlmanage" in line and "grep" not in line:
                    ql_info["qlmanage_procs"].append(line.strip())
                if "QuickLookUIService" in line and "grep" not in line:
                    ql_info["ql_ui_service_procs"].append(line.strip())
        except Exception as e:
            ql_info["ps_error"] = str(e)
        try:
            osa = subprocess.run(
                [
                    "/usr/bin/osascript",
                    "-e",
                    'tell application "System Events" to get {name of every process whose visible is true, name of every window of process "Finder"}',
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            ql_info["osascript_out"] = osa.stdout.strip()
            ql_info["osascript_err"] = osa.stderr.strip()
        except Exception as e:
            ql_info["osascript_error"] = str(e)
        state["quicklook"] = ql_info

    if check_volumes:
        vols = sorted(os.listdir("/Volumes")) if os.path.isdir("/Volumes") else []
        hi_plist = {}
        attached_images = []
        try:
            hi = subprocess.run(["/usr/bin/hdiutil", "info", "-plist"], capture_output=True, timeout=10)
            if hi.returncode == 0 and hi.stdout:
                hi_plist = plistlib.loads(hi.stdout)
                for img in hi_plist.get("images", []):
                    mps = [
                        se.get("mount-point")
                        for se in img.get("system-entities", [])
                        if se.get("mount-point")
                    ]
                    attached_images.append(
                        {
                            "image_path": img.get("image-path", ""),
                            "mount_points": mps,
                        }
                    )
        except Exception as e:
            collect_errors.append(f"hdiutil_info_error: {e}")

        # Capture volume UUIDs for currently mounted volumes
        vol_uuids = {}
        for v in vols:
            vp = f"/Volumes/{v}"
            try:
                di = subprocess.run(
                    ["/usr/sbin/diskutil", "info", "-plist", vp], capture_output=True, timeout=10
                )
                if di.returncode == 0 and di.stdout:
                    dinfo = plistlib.loads(di.stdout)
                    vol_uuids[v] = dinfo.get("VolumeUUID", "")
            except Exception:
                pass

        state["volumes"] = {
            "mounted": vols,
            "volume_uuids": vol_uuids,
            "attached_images": attached_images,
        }

        if dmg_path and os.path.exists(dmg_path):
            real_dmg = os.path.realpath(dmg_path)
            existing_mp = None
            for img in attached_images:
                if os.path.realpath(img.get("image_path", "")) == real_dmg and img.get("mount_points"):
                    existing_mp = img["mount_points"][0]
                    break
            if existing_mp and os.path.isdir(existing_mp):
                # Already mounted (e.g. empty mode or user forgot to eject): scan directly without re-attaching
                state["dmg_audit"] = {
                    "attached_ok": True,
                    "source": "already_mounted",
                    "mount_point": existing_mp,
                    "files": scan_dir(Path(existing_mp)),
                }
            else:
                # Ejected: attach read-only to audit contents without changing final mount state
                mount_pt = "/tmp/duplexcua-dmg-audit"
                os.makedirs(mount_pt, exist_ok=True)
                att = subprocess.run(
                    [
                        "/usr/bin/hdiutil",
                        "attach",
                        "-readonly",
                        "-nobrowse",
                        "-mountpoint",
                        mount_pt,
                        dmg_path,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if att.returncode == 0:
                    try:
                        state["dmg_audit"] = {
                            "attached_ok": True,
                            "source": "readonly_attach",
                            "mount_point": mount_pt,
                            "files": scan_dir(Path(mount_pt)),
                        }
                    finally:
                        subprocess.run(
                            ["/usr/bin/hdiutil", "detach", mount_pt, "-force"],
                            capture_output=True,
                            timeout=15,
                        )
                else:
                    state["dmg_audit"] = {"attached_ok": False, "stderr": att.stderr}
                    collect_errors.append(f"dmg_audit_attach_failed: {att.stderr.strip()}")

    state["collect_errors"] = collect_errors
    state["collect_ok"] = len(collect_errors) == 0
    state["app"] = "finder"
    return state
