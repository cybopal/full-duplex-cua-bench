"""PyObjC bridge for native accessibility, keyboard and pointer operations."""

import os
import plistlib
import re
import subprocess
import time

KEYCODES = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "return": 36,
    "enter": 36,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "tab": 48,
    "space": 49,
    "`": 50,
    "delete": 51,
    "backspace": 51,
    "escape": 53,
    "esc": 53,
    "f5": 96,
    "f6": 97,
    "f7": 98,
    "f3": 99,
    "f8": 100,
    "f9": 101,
    "f11": 103,
    "f10": 109,
    "f12": 111,
    "home": 115,
    "pageup": 116,
    "forwarddelete": 117,
    "f4": 118,
    "end": 119,
    "f2": 120,
    "pagedown": 121,
    "f1": 122,
    "insert": 114,
    "help": 114,
    "f13": 105,
    "f14": 107,
    "f15": 113,
    "f16": 106,
    "f17": 64,
    "f18": 79,
    "f19": 80,
    "f20": 90,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
}
MODIFIER_KEYCODES = {"cmd": 55, "shift": 56, "alt": 58, "ctrl": 59}

from guest.native import Native


class MacBackend(Native):
    def __init__(self):
        import AppKit
        import ApplicationServices as AS
        import Quartz
        import Foundation

        if not AS.AXIsProcessTrusted():
            raise RuntimeError("Guest Python lacks Accessibility permission")
        self.AK, self.AS, self.Q, self.F = AppKit, AS, Quartz, Foundation
        self.ws = AppKit.NSWorkspace.sharedWorkspace()
        self.read_errors = {}
        self.read_only = False
        self.enabled_pids = set()

    def observation_backend(self):
        # AX APIs are invoked from an independent reader; no shared mutable error counters,
        # model references or NSWorkspace cache accesses are needed by snapshot().
        view = object.__new__(MacBackend)
        view.AK, view.AS, view.Q, view.F = self.AK, self.AS, self.Q, self.F
        view.read_errors = {}
        view.read_only = True
        return view

    def begin_observation(self):
        self.read_errors = {}

    def attr(self, node, name):
        try:
            err, value = self.AS.AXUIElementCopyAttributeValue(node, name, None)
        except Exception:
            err, value = "exception", None
        if err == 0:
            return value
        # Missing optional attributes are ordinary; transient errors make the tree incomplete.
        if err not in (-25205, -25212):
            key = "attribute_" + str(err) + "_" + name
            self.read_errors[key] = self.read_errors.get(key, 0) + 1
        return None

    def frontmost(self):
        # Read AX system-wide focused app live; fall back to lsappinfo when AXFocusedApplication fails (e.g. -25204 over SSH).
        root = self.AS.AXUIElementCreateSystemWide()
        self.AS.AXUIElementSetMessagingTimeout(root, 0.3)
        prev_errors = dict(getattr(self, "read_errors", {}))
        focused = self.attr(root, "AXFocusedApplication")
        if focused is not None:
            err, pid = self.AS.AXUIElementGetPid(focused, None)
            if err:
                raise RuntimeError("Cannot read foreground PID")
            app = self.AK.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                raise RuntimeError("Foreground application exited; retry observation")
            return {"bundle_id": str(app.bundleIdentifier() or ""), "pid": int(pid)}
        front = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=2)
        asn = front.stdout.strip()
        if front.returncode == 0 and asn:
            info = subprocess.run(
                ["/usr/bin/lsappinfo", "info", "-only", "bundleid", "-only", "pid", asn],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if info.returncode == 0:
                bid_m = re.search(r'"CFBundleIdentifier"="([^"]*)"', info.stdout)
                pid_m = re.search(r'"pid"=(\d+)', info.stdout)
                if pid_m:
                    if hasattr(self, "read_errors"):
                        self.read_errors = prev_errors
                    pid = int(pid_m.group(1))
                    bid = bid_m.group(1) if bid_m else ""
                    if not bid:
                        app = self.AK.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                        if app is not None:
                            bid = str(app.bundleIdentifier() or "")
                    return {"bundle_id": bid, "pid": pid}
        raise RuntimeError("No foreground application")

    def roots(self):
        app = self.frontmost()
        root = self.AS.AXUIElementCreateApplication(app["pid"])
        self.AS.AXUIElementSetMessagingTimeout(root, 0.3)
        # Electron and LibreOffice expose fuller trees after these opt-in attributes.
        if not self.read_only and app["pid"] not in self.enabled_pids:
            for name in ("AXManualAccessibility", "AXEnhancedUserInterface"):
                self.AS.AXUIElementSetAttributeValue(root, name, True)
            self.enabled_pids.add(app["pid"])
        windows = list(self.attr(root, "AXWindows") or [])
        focused = self.attr(root, "AXFocusedWindow")
        if focused is not None and focused not in windows:
            windows.insert(0, focused)
        menu = self.attr(root, "AXMenuBar")
        return app, windows + ([menu] if menu is not None else [])

    def attributes(self, node):
        return {
            k: self.attr(node, v)
            for k, v in {
                "role": "AXRole",
                "title": "AXTitle",
                "value": "AXValue",
                "description": "AXDescription",
                "enabled": "AXEnabled",
                "focused": "AXFocused",
                "selected": "AXSelected",
            }.items()
        }

    def children(self, node, limit):
        children, incomplete = [], False
        for attr in ("AXChildren", "AXContents", "AXRows"):
            err, count = self.AS.AXUIElementGetAttributeValueCount(node, attr, None)
            if err in (-25205, -25212):
                continue
            if err:
                incomplete = True
                continue
            count = int(count)
            take = min(count, max(0, limit - len(children)))
            if count > take:
                incomplete = True
            if not take:
                continue
            err, values = self.AS.AXUIElementCopyAttributeValues(node, attr, 0, take, None)
            if err:
                incomplete = True
                continue
            for child in values or []:
                if child not in children:
                    children.append(child)
        return children, incomplete

    def act(self, node, action, value):
        if action == "select":
            parent = self.attr(node, "AXParent")
            seen = set()
            while parent is not None and parent not in seen and len(seen) < 16:
                seen.add(parent)
                for attr in ("AXSelectedRows", "AXSelectedChildren"):
                    if self.AS.AXUIElementSetAttributeValue(parent, attr, [node]) == 0:
                        return True
                parent = self.attr(parent, "AXParent")
            return self.AS.AXUIElementSetAttributeValue(node, "AXSelected", True) == 0
        attrs = {
            "set_value": ("AXValue", value),
            "focus": ("AXFocused", True),
            "select": ("AXSelected", True),
        }
        if action in attrs:
            attr, val = attrs[action]
            return self.AS.AXUIElementSetAttributeValue(node, attr, val) == 0
        names = {"press": "AXPress", "expand": "AXShowMenu", "scroll_to": "AXScrollToVisible"}
        return self.AS.AXUIElementPerformAction(node, names[action]) == 0

    def key(self, key, modifiers=()):
        Q = self.Q
        modifiers = tuple(modifiers)
        if key.lower() not in KEYCODES:
            raise ValueError("Unknown key")
        flags = 0
        for mod in modifiers:
            flags |= {
                "cmd": Q.kCGEventFlagMaskCommand,
                "ctrl": Q.kCGEventFlagMaskControl,
                "alt": Q.kCGEventFlagMaskAlternate,
                "shift": Q.kCGEventFlagMaskShift,
            }[mod]
        try:
            for down in (True, False):
                event = Q.CGEventCreateKeyboardEvent(None, KEYCODES[key.lower()], down)
                Q.CGEventSetFlags(event, flags)
                Q.CGEventPost(Q.kCGHIDEventTap, event)
                time.sleep(0.01)
        finally:
            # Release the modifiers; otherwise guest HID state keeps them and later clicks/typing inherit them.
            for mod in modifiers:
                event = Q.CGEventCreateKeyboardEvent(None, MODIFIER_KEYCODES[mod], False)
                Q.CGEventSetFlags(event, 0)
                Q.CGEventPost(Q.kCGHIDEventTap, event)
                time.sleep(0.01)

    def release_modifiers(self):
        # Service start: lift modifiers left held in guest HID state by earlier automation (e.g. setup scripts).
        Q = self.Q
        mask = (
            Q.kCGEventFlagMaskCommand
            | Q.kCGEventFlagMaskShift
            | Q.kCGEventFlagMaskAlternate
            | Q.kCGEventFlagMaskControl
        )
        if not Q.CGEventSourceFlagsState(Q.kCGEventSourceStateHIDSystemState) & mask:
            return False
        for code in MODIFIER_KEYCODES.values():
            event = Q.CGEventCreateKeyboardEvent(None, code, False)
            Q.CGEventSetFlags(event, 0)
            Q.CGEventPost(Q.kCGHIDEventTap, event)
            time.sleep(0.01)
        return True

    def type_text(self, text):
        for char in text.replace("\r\n", "\n"):
            if char in ("\n", "\r", "\t"):
                self.key("tab" if char == "\t" else "return")
                continue
            for down in (True, False):
                event = self.Q.CGEventCreateKeyboardEvent(None, 0, down)
                # CGEvent length is UTF-16 code units, including surrogate pairs.
                self.Q.CGEventKeyboardSetUnicodeString(event, len(char.encode("utf-16-le")) // 2, char)
                self.Q.CGEventPost(self.Q.kCGHIDEventTap, event)
                time.sleep(0.01)

    def resolve_app(self, bundle):
        url = self.ws.URLForApplicationWithBundleIdentifier_(bundle)
        if url is None:
            raise ValueError("Application bundle ID not found")
        return self.bundle_at(str(url.path()))

    def bundle_at(self, path):
        with open(os.path.join(path, "Contents", "Info.plist"), "rb") as f:
            return plistlib.load(f)["CFBundleIdentifier"]

    def default_app(self, path):
        url = self.ws.URLForApplicationToOpenURL_(self.F.NSURL.fileURLWithPath_(path))
        if url is None:
            raise ValueError("No default application")
        return self.bundle_at(str(url.path()))

    def activate(self, bundle):
        # Only called with a resolved, policy-checked bundle ID.
        url = self.ws.URLForApplicationWithBundleIdentifier_(bundle)
        if not self.ws.openURL_(url):
            return False
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for app in self.AK.NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle):
                app.activateWithOptions_(self.AK.NSApplicationActivateIgnoringOtherApps)
                root = self.AS.AXUIElementCreateApplication(app.processIdentifier())
                window = self.attr(root, "AXFocusedWindow")
                if window is not None:
                    self.AS.AXUIElementPerformAction(window, "AXRaise")
            try:
                if self.frontmost()["bundle_id"] == bundle:
                    return True
            except RuntimeError:
                pass
            time.sleep(0.05)
        return False

    def open_file(self, path, bundle):
        # Pin the already-checked handler; avoid default-handler TOCTOU.
        url = self.ws.URLForApplicationWithBundleIdentifier_(bundle)
        return bool(self.ws.openFile_withApplication_(path, str(url.path())))

    def enforce_policy(self, policy):
        violations = []
        self.last_inventory = []
        # Fresh kernel PID inventory per pass; no run-loop-dependent application list.
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid="], capture_output=True, text=True, timeout=2, check=True
        )
        for raw in result.stdout.split():
            app = self.AK.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(raw))
            if app is None:
                continue
            bid = str(app.bundleIdentifier() or "")
            executable = app.executableURL()
            name = os.path.basename(str(executable.path())).casefold() if executable else ""
            if bid:
                self.last_inventory.append({"pid": int(raw), "bundle_id": bid, "executable": name})
            if bid.casefold() in policy.denied or name in {
                "terminal",
                "iterm2",
                "iterm",
                "warp",
                "ghostty",
                "kitty",
                "alacritty",
                "wezterm",
                "wezterm-gui",
            }:
                violations.append(
                    {
                        "bundle_id": bid,
                        "pid": int(app.processIdentifier()),
                        "terminated": bool(app.forceTerminate()),
                    }
                )
        return violations

    def screen_info(self):
        Q = self.Q
        display = Q.CGMainDisplayID()
        bounds = Q.CGDisplayBounds(display)
        mode = Q.CGDisplayCopyDisplayMode(display)
        if mode is None:
            raise RuntimeError("Cannot read main display mode")
        return {
            "display_id": int(display),
            "bounds": (
                float(bounds.origin.x),
                float(bounds.origin.y),
                float(bounds.size.width),
                float(bounds.size.height),
            ),
            "native_size": (
                int(Q.CGDisplayModeGetPixelWidth(mode)),
                int(Q.CGDisplayModeGetPixelHeight(mode)),
            ),
        }

    def geometry(self, node):
        pos, size = self.attr(node, "AXPosition"), self.attr(node, "AXSize")
        if pos is None or size is None:
            return None
        ok1, point = self.AS.AXValueGetValue(pos, self.AS.kAXValueCGPointType, None)
        ok2, extent = self.AS.AXValueGetValue(size, self.AS.kAXValueCGSizeType, None)
        if not ok1 or not ok2:
            return None
        return float(point.x), float(point.y), float(extent.width), float(extent.height)

    def pointer(self, action, point, to_point=None, duration_s=0.4, dx=0, dy=0):
        Q = self.Q
        button = Q.kCGMouseButtonRight if action == "right_click" else Q.kCGMouseButtonLeft

        def post(kind, location, clicks=None):
            event = Q.CGEventCreateMouseEvent(None, kind, location, button)
            if event is None:
                raise RuntimeError("CGEvent mouse creation failed")
            if clicks is not None:
                Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, clicks)
            Q.CGEventPost(Q.kCGHIDEventTap, event)

        post(Q.kCGEventMouseMoved, point)
        if action == "move_pointer":
            return
        if action == "scroll":
            # Wheel deltas are lines, not image pixels; do not apply display scaling.
            event = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 2, dy, dx)
            if event is None:
                raise RuntimeError("CGEvent scroll creation failed")
            Q.CGEventSetLocation(event, point)
            Q.CGEventPost(Q.kCGHIDEventTap, event)
        elif action == "drag":
            post(Q.kCGEventLeftMouseDown, point)
            try:
                steps = max(2, int(duration_s * 60))
                for i in range(1, steps + 1):
                    at = tuple(point[k] + (to_point[k] - point[k]) * i / steps for k in (0, 1))
                    post(Q.kCGEventLeftMouseDragged, at)
                    time.sleep(duration_s / steps)
            finally:
                post(Q.kCGEventLeftMouseUp, to_point)
        else:
            down = Q.kCGEventRightMouseDown if action == "right_click" else Q.kCGEventLeftMouseDown
            up = Q.kCGEventRightMouseUp if action == "right_click" else Q.kCGEventLeftMouseUp
            for clicks in range(1, 3 if action == "double_click" else 2):
                post(down, point, clicks)
                try:
                    time.sleep(0.03)
                finally:
                    post(up, point, clicks)
                time.sleep(0.04)
