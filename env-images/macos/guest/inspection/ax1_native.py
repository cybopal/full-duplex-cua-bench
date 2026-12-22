"""AX1 native operations. Semantic operations retained alongside AX2 geometry and pointer support."""

import time
from .ax_core import AXError

AX1_VERSION = "ax3-2026-11-29.3"
AX_PROFILE_CAPABILITIES = {"geometry": True, "coordinate_actions": True, "screenshots": False}


def profile_evidence(track):
    return (
        {"adapter_version": AX1_VERSION, "profile_capabilities": dict(AX_PROFILE_CAPABILITIES)}
        if track == "ax"
        else {}
    )


TEXT_ATTRS = ("AXSelectedTextRange", "AXSelectedText", "AXNumberOfCharacters")
ACTION_NAMES = {
    "press": "AXPress",
    "show_menu": "AXShowMenu",
    "expand": "AXShowMenu",
    "scroll_to": "AXScrollToVisible",
}
SCROLL_NAMES = {d: "AXScroll" + d.title() + "ByPage" for d in ("up", "down", "left", "right")}


def utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def utf16_slice(text, start, end):
    try:
        return text.encode("utf-16-le")[start * 2 : end * 2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise AXError("INVALID_TEXT_RANGE", "Range splits a UTF-16 surrogate pair") from exc


class AX1Native:
    def ax1_names(self, node, parameterized=False):
        method = (
            self.AS.AXUIElementCopyParameterizedAttributeNames
            if parameterized
            else self.AS.AXUIElementCopyAttributeNames
        )
        err, names = method(node, None)
        if err:
            raise AXError("AX_READ_FAILED", "Cannot enumerate attributes: " + str(err))
        return list(names or [])

    def ax1_actions(self, node):
        err, names = self.AS.AXUIElementCopyActionNames(node, None)
        if err:
            raise AXError("AX_READ_FAILED", "Cannot enumerate actions: " + str(err))
        return list(names or [])

    def ax1_writable(self, node, name):
        err, writable = self.AS.AXUIElementIsAttributeSettable(node, name, None)
        return err == 0 and bool(writable)

    def ax1_set(self, node, name, value):
        if not self.ax1_writable(node, name):
            raise AXError("AX_UNSUPPORTED", name + " is not writable on this element")
        err = self.AS.AXUIElementSetAttributeValue(node, name, value)
        if err:
            raise AXError("AX_WRITE_FAILED", name + " failed: " + str(err))

    def ax1_range(self, value):
        if value is None:
            return None
        ok, result = self.AS.AXValueGetValue(value, self.AS.kAXValueCFRangeType, None)
        if not ok:
            raise AXError("AX_READ_FAILED", "Cannot decode AXSelectedTextRange")
        start, length = (result.location, result.length) if hasattr(result, "location") else result
        return {"start": int(start), "end": int(start + length), "unit": "utf16"}

    def ax1_make_range(self, start, end):
        value = self.AS.AXValueCreate(self.AS.kAXValueCFRangeType, (start, end - start))
        if value is None:
            raise AXError("AX_UNSUPPORTED", "Cannot create native CFRange")
        return value

    def ax1_child_page(self, node, attribute, offset, limit):
        err, count = self.AS.AXUIElementGetAttributeValueCount(node, attribute, None)
        if err in (-25205, -25212):
            return [], 0
        if err:
            raise AXError("AX_READ_FAILED", attribute + " count failed: " + str(err))
        take = min(limit, max(0, int(count) - offset))
        if not take:
            return [], int(count)
        err, values = self.AS.AXUIElementCopyAttributeValues(node, attribute, offset, take, None)
        if err:
            raise AXError("AX_READ_FAILED", attribute + " page failed: " + str(err))
        values = list(values or [])
        if len(values) != take:
            raise AXError("UNSTABLE_OBSERVATION", "Child collection changed during read")
        return values, int(count)

    def ax1_body_ready(self, window, deadline):
        # A bounded heuristic over the window only. Menus and title-bar buttons do not count.
        pending, seen = [window], set()
        while pending and len(seen) < 256 and time.monotonic() < deadline:
            node = pending.pop(0)
            if node in seen:
                continue
            seen.add(node)
            role = self.attr(node, "AXRole")
            if role in ("AXTextArea", "AXTextField", "AXStaticText"):
                value = self.attr(node, "AXValue")
                if isinstance(value, str) and value.strip():
                    return True
            if role in ("AXOutline", "AXTable", "AXList"):
                children, _ = self.ax1_child_page(node, "AXChildren", 0, 1)
                if children:
                    return True
            children, _ = self.ax1_child_page(node, "AXChildren", 0, 32)
            pending.extend(children)
        return False

    def ax1_window(self, app):
        root = self.AS.AXUIElementCreateApplication(app["pid"])
        self.AS.AXUIElementSetMessagingTimeout(root, 0.3)
        window = self.attr(root, "AXFocusedWindow")
        return window if window is not None else self.attr(root, "AXMainWindow")

    def ax1_context(self, expected=None, wait_s=2.0):
        app = self.frontmost()
        if expected and app["bundle_id"] != expected:
            return (
                app,
                [],
                {
                    "target_matches": False,
                    "expected_bundle_id": expected,
                    "warning": "Foreground is not the expected application",
                },
                None,
                None,
            )
        root = self.AS.AXUIElementCreateApplication(app["pid"])
        self.AS.AXUIElementSetMessagingTimeout(root, 0.3)
        window = self.attr(root, "AXFocusedWindow")
        source = "AXFocusedWindow"
        if window is None:
            window = self.attr(root, "AXMainWindow")
            source = "AXMainWindow fallback"
        status = {"target_matches": True, "expected_bundle_id": expected, "window_source": source}
        if window is None:
            status.update(window_unavailable=True, warning="No focused or main window is exposed")
        electron = app["bundle_id"].lower() in {
            "md.obsidian",
            "com.microsoft.vscode",
            "com.microsoft.vscodeinsiders",
        }
        if electron:
            writes = {}
            for name in ("AXManualAccessibility", "AXEnhancedUserInterface"):
                writes[name] = int(self.AS.AXUIElementSetAttributeValue(root, name, True))
            deadline = time.monotonic() + wait_s
            ready = False
            while window is not None and time.monotonic() < deadline:
                if self.frontmost() != app:
                    raise AXError("UNSTABLE_OBSERVATION", "Foreground changed while enabling accessibility")
                if self.ax1_body_ready(window, deadline):
                    ready = True
                    break
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
                window = self.attr(root, "AXFocusedWindow") or self.attr(root, "AXMainWindow")
            status["accessibility"] = {
                "enable_results": writes,
                "body_ready": ready,
                "timed_out": not ready,
                "wait_s": wait_s,
                "readiness_scope": "heuristic: nonempty text or populated list in window; not proof of complete editor text",
            }
            if not ready:
                status["warning"] = (
                    "ELECTRON_AX_TIMEOUT: window body did not become observable before deadline"
                )
        menu = self.attr(root, "AXMenuBar")
        focus = self.attr(root, "AXFocusedUIElement")
        return app, [n for n in (window, menu) if n is not None], status, focus, window

    def ax1_details(self, node):
        names = self.ax1_names(node)
        actions = self.ax1_actions(node)
        writable = [
            n
            for n in (
                "AXValue",
                "AXFocused",
                "AXSelected",
                "AXSelectedRows",
                "AXSelectedChildren",
                "AXSelectedTextRange",
            )
            if n in names and self.ax1_writable(node, n)
        ]
        attrs = self.attributes(node)
        attrs.update(
            actions=actions,
            writable_attributes=writable,
            selected_text=self.attr(node, "AXSelectedText") if "AXSelectedText" in names else None,
            selected_text_range=self.ax1_range(self.attr(node, "AXSelectedTextRange"))
            if "AXSelectedTextRange" in names
            else None,
            character_count=self.attr(node, "AXNumberOfCharacters")
            if "AXNumberOfCharacters" in names
            else None,
            editable=True if "AXValue" in writable else self.attr(node, "AXEditable"),
            secure=self.attr(node, "AXSubrole") == "AXSecureTextField",
        )
        attrs["selection_attributes"] = [n for n in ("AXSelectedRows", "AXSelectedChildren") if n in names]
        return attrs

    def ax1_text(self, node, start, end):
        if self.attr(node, "AXSubrole") == "AXSecureTextField":
            raise AXError("AX_UNSUPPORTED", "Secure text is not exposed")
        value = self.attr(node, "AXValue")
        if isinstance(value, str):
            total = utf16_length(value)
            if start > total:
                raise AXError("INVALID_TEXT_RANGE", "Start exceeds text length")
            return utf16_slice(value, start, min(end, total)), total
        count = self.attr(node, "AXNumberOfCharacters")
        if count is None or "AXStringForRange" not in self.ax1_names(node, True):
            raise AXError("AX_UNSUPPORTED", "No textual AXValue or AXStringForRange/AXNumberOfCharacters")
        if start > int(count):
            raise AXError("INVALID_TEXT_RANGE", "Start exceeds text length")
        err, text = self.AS.AXUIElementCopyParameterizedAttributeValue(
            node, "AXStringForRange", self.ax1_make_range(start, min(end, int(count))), None
        )
        if err or not isinstance(text, str):
            raise AXError("AX_READ_FAILED", "AXStringForRange failed: " + str(err))
        return text, int(count)

    def ax1_select_text(self, node, start=None, end=None, text=None, occurrence=None):
        if text is not None:
            value, total = self.ax1_text(node, 0, 1000000)
            if total > 1000000:
                raise AXError(
                    "AX_TEXT_LIMIT", "Exact match limited to 1,000,000 UTF-16 units; use explicit offsets"
                )
            positions, offset = [], 0
            while True:
                found = value.find(text, offset)
                if found < 0:
                    break
                positions.append(found)
                offset = found + 1
            if not positions:
                raise AXError("TEXT_NOT_FOUND", "Exact text is not present in this element")
            if occurrence is None and len(positions) != 1:
                raise AXError("AMBIGUOUS_TEXT", "Multiple matches; specify zero-based occurrence")
            index = 0 if occurrence is None else occurrence
            if index >= len(positions):
                raise AXError("TEXT_NOT_FOUND", "Occurrence exceeds match count")
            start = utf16_length(value[: positions[index]])
            end = start + utf16_length(text)
        selected, total = self.ax1_text(node, start, end)
        if end > total:
            raise AXError("INVALID_TEXT_RANGE", "End exceeds text length")
        self.ax1_set(node, "AXSelectedTextRange", self.ax1_make_range(start, end))
        actual = self.ax1_range(self.attr(node, "AXSelectedTextRange"))
        actual_text = self.attr(node, "AXSelectedText")
        if actual != {"start": start, "end": end, "unit": "utf16"}:
            raise AXError("AX_VERIFY_FAILED", "Requested range not retained; actual=" + str(actual))
        if actual_text is not None and actual_text != selected:
            raise AXError("AX_VERIFY_FAILED", "Selected text readback differs; observe again")
        return {
            "selected_text": actual_text if actual_text is not None else selected,
            "selected_text_source": "AXSelectedText"
            if actual_text is not None
            else "text at verified AXSelectedTextRange",
            "selected_text_range": actual,
        }

    def ax1_selection_owner(self, nodes):
        chains = []
        for node in nodes:
            chain, parent = [], self.attr(node, "AXParent")
            while parent is not None and parent not in chain and len(chain) < 64:
                chain.append(parent)
                parent = self.attr(parent, "AXParent")
            chains.append(chain)
        for owner in chains[0]:
            if all(owner in chain for chain in chains):
                for name in ("AXSelectedRows", "AXSelectedChildren"):
                    if self.ax1_writable(owner, name):
                        return owner, name
        raise AXError(
            "AX_UNSUPPORTED", "Elements need a common ancestor with writable AXSelectedRows/Children"
        )

    def ax1_select_many(self, nodes, mode):
        owner, name = self.ax1_selection_owner(nodes)
        current = self.attr(owner, name)
        if current is None:
            raise AXError("AX_READ_FAILED", "Cannot read selection before update")
        current = list(current)
        wanted = (
            list(nodes)
            if mode == "replace"
            else (
                [*current, *[n for n in nodes if n not in current]]
                if mode == "add"
                else [n for n in current if n not in nodes]
            )
        )
        self.ax1_set(owner, name, wanted)
        actual = self.attr(owner, name)
        if actual is None:
            raise AXError("AX_VERIFY_FAILED", "Selection changed but readback unavailable")
        return list(actual), set(actual) == set(wanted), name

    def ax1_perform(self, node, action, value=None):
        if action == "select":
            try:
                actual, matched, _ = self.ax1_select_many([node], "replace")
            except AXError as exc:
                if exc.code != "AX_UNSUPPORTED":
                    raise
                self.ax1_set(node, "AXSelected", True)
                if self.attr(node, "AXSelected") is not True:
                    raise AXError("AX_VERIFY_FAILED", "AXSelected readback differs")
                return {
                    "selection_mode": "set_selected_flag",
                    "selected": True,
                    "selection_note": "Other selected members may remain; use select_many for an exact set",
                }
            if not matched:
                raise AXError("AX_VERIFY_FAILED", "Selection readback differs")
            return {"selection_mode": "replace_container_selection", "selected": True}
        attr = {"focus": "AXFocused", "set_value": "AXValue"}.get(action)
        if attr:
            self.ax1_set(node, attr, True if action == "focus" else value)
            if self.attr(node, attr) != (True if action == "focus" else value):
                raise AXError("AX_VERIFY_FAILED", attr + " readback differs")
            return
        native = ACTION_NAMES[action]
        if native not in self.ax1_actions(node):
            raise AXError("AX_UNSUPPORTED", native + " is not advertised by this element")
        err = self.AS.AXUIElementPerformAction(node, native)
        if err:
            raise AXError("AX_ACTION_FAILED", native + " failed: " + str(err))

    def ax1_scroll(self, node, direction, amount):
        native = SCROLL_NAMES[direction]
        if native not in self.ax1_actions(node):
            raise AXError("AX_UNSUPPORTED", native + " is not advertised; no coordinate/key fallback")
        for index in range(amount):
            err = self.AS.AXUIElementPerformAction(node, native)
            if err:
                raise AXError(
                    "AX_ACTION_FAILED", "%s failed after %d page actions: %s" % (native, index, err)
                )
        return native
