"""AX-only GUI operations. Every action reacquires a full element tree.
No scripts targeting application object models, no screenshots/OCR, no target-file writes.
"""

import time
from pathlib import Path
from .ax_client import ProbeClient, center_of, read_failure, read_delays, transient_read

BUNDLES = {
    "music": "com.apple.Music",
    "notes": "md.obsidian",
    "textedit": "com.apple.TextEdit",
    "stickies": "com.apple.Stickies",
    "clock": "com.apple.clock",
    "apple_notes": "com.apple.Notes",
    "contacts": "com.apple.AddressBook",
    "calendar": "com.apple.iCal",
    "reminders": "com.apple.reminders",
}


def subtree(ns, root):
    ids = {root}
    for _ in range(60):
        new = ids | {n["id"] for n in ns if n.get("parent_id") in ids}
        if new == ids:
            return [n for n in ns if n["id"] in ids]
        ids = new
    raise RuntimeError("AX subtree incomplete")


def notes_sidebar(ns):
    """Identify the folder outline by the built-in Notes row, not AX order."""
    candidates = []
    for root in ns:
        if root["role"] != "AXOutline" or (root.get("visibility") or {}).get("ax_hidden") is True:
            continue
        scope = subtree(ns, root["id"])
        if any(
            n["role"] in ("AXStaticText", "AXTextField")
            and n.get("value") in ("Notes", "On My Mac", "iCloud")
            for n in scope
        ):
            candidates.append(scope)
    if len(candidates) > 1:
        raise ValueError("One full sidebar outline required")
    return candidates[0] if candidates else []


def contact_sidebar(ns):
    outlines = [n for n in ns if n["role"] == "AXOutline"]
    roots = [
        n for n in outlines if "Contact Lists List" in (n.get("description"), n.get("title"), n.get("value"))
    ]
    if not roots:
        roots = [
            n
            for n in outlines
            if any(
                x["role"] == "AXStaticText" and x.get("value") == "All Contacts" for x in subtree(ns, n["id"])
            )
        ]
    if len(roots) != 1:
        raise RuntimeError("Contacts sidebar missing/ambiguous")
    return subtree(ns, roots[0]["id"])


class UI:
    collecting = False  # Only audit entry points opt in, never setup/reference.

    def __init__(self, app, log):
        self.app = app
        self.bundle = BUNDLES[app]
        self.c = ProbeClient(log)
        self.trace = []

    def check(self, r):
        self.trace.append(r)
        if not r.get("ok"):
            raise read_failure(r)
        return r

    def activate(self, *, reopen=False):
        # The earlier running check can race a quit. Only take_db may reopen.
        if self.collecting and not reopen:
            self._activation_page = None
            self.c.reactivate_running(self.bundle)
        else:
            self.check(self.c.activate(self.bundle))
        delays = read_delays(self.bundle, self.collecting)
        attempts = max(8, len(delays) + 1)
        for attempt in range(attempts):
            r = self._foreground_probe()
            if r.get("ok"):
                return
            self.trace.append(r)
            error = r.get("error") or {}
            code = error.get("code")
            if code not in ("TARGET_MISMATCH", "STALE_OBSERVATION", "UNSTABLE_OBSERVATION") and not (
                self.collecting and transient_read([error], {})
            ):
                self.check(r)
            if attempt + 1 == attempts:
                break
            if not self.collecting:
                self.check(self.c.activate(self.bundle, wait=1.0))
            elif code == "TARGET_MISMATCH":
                self.c.reactivate_running(self.bundle)
            else:
                time.sleep(delays[min(attempt, len(delays) - 1)])
        raise RuntimeError("Target application did not become foreground: " + str(r))

    def _foreground_probe(self):
        return self.c.observe(expected_bundle_id=self.bundle, max_nodes=1, max_depth=1, wait_s=0.5)

    def nodes(self):
        options = {"collecting": True} if self.collecting else {}
        for attempt in range(4):
            try:
                o, ns = self.c.observe_all(
                    expected_bundle_id=self.bundle, max_depth=50, max_pages=30, **options
                )
                if o.get("truncated") or o.get("depth_limited"):
                    raise RuntimeError("AX tree truncated")
                self.last = o
                return ns
            except RuntimeError as exc:
                if self.collecting:
                    raise  # observe_all owns the entire retry budget
                code = getattr(exc, "ax_code", None)
                if attempt < 3 and (
                    code == "STALE_OBSERVATION"
                    or (
                        code == "TARGET_MISMATCH"
                        and self.bundle in ("md.obsidian", "ai.elementlabs.lmstudio")
                    )
                ):
                    self.activate()
                    continue
                raise

    def matches(self, ns, role=None, text=None, field=None):
        return [
            n
            for n in ns
            if (role is None or n.get("role") == role)
            and (
                text is None
                or (
                    n.get(field) == text
                    if field
                    else text in [n.get("title"), n.get("description"), n.get("value")]
                )
            )
        ]

    def one(self, role=None, text=None, field=None):
        ns = self.nodes()
        hits = self.matches(ns, role, text, field)
        if len(hits) != 1:
            raise RuntimeError(f"Expected one {role}/{text}/{field}, found {len(hits)}")
        return hits[0]

    def press(self, role=None, text=None, field=None):
        n = self.one(role, text, field)
        r = self.c.elem_act(self.last["observation_id"], n["id"])
        if not r.get("ok") and (r.get("error") or {}).get("code") == "AX_ACTION_FAILED":
            self.trace.append(r)
            # The failed action consumed the observation. Reacquire the unique
            # target and use its current AX bounds, never an old/guessed point.
            n = self.one(role, text, field)
            pos = center_of(n)
            if pos:
                self.check(self.c.click(*pos))
                return
        self.check(r)

    def click(self, role=None, text=None, field=None, double=False):
        n = self.one(role, text, field)
        pos = center_of(n)
        if not pos:
            raise RuntimeError("Missing element rectangle")
        self.check((self.c.double_click if double else self.c.click)(*pos))

    def contact_nodes(self, ns):
        containers = [n for n in ns if n["role"] in ("AXTable", "AXOutline")]
        if self.collecting and self.app == "contacts":
            cards = [
                n
                for n in containers
                if "Contact List" in (n.get("description"), n.get("title"), n.get("value"))
            ]
            if len(cards) != 1:
                raise RuntimeError("Contacts card outline missing/ambiguous")
            sidebar = {n["id"] for n in contact_sidebar(ns)}
            ns = subtree(ns, cards[0]["id"])
            if any(n["id"] in sidebar for n in ns):
                raise RuntimeError("Contacts card outline overlaps sidebar")
            containers = cards
        if not containers:
            return ns  # legacy flat AX trees still require a unique exact match
        ids = {n["id"] for root in containers for n in subtree(ns, root["id"]) if n["role"] == "AXRow"}
        return [n for row in ids for n in subtree(ns, row)]

    def contact_select(self, name):
        ns = self.nodes()
        hits = self.matches(self.contact_nodes(ns), "AXStaticText", name)
        # De-duplicate descendants shared by nested rows, not distinct cards.
        hits = list({n["id"]: n for n in hits}.values())
        if len(hits) != 1:
            raise RuntimeError("Contact list card missing/ambiguous: " + name)
        if self.collecting and self.app == "contacts":
            # Never resolve a scoped card again by global label or expired AX ID.
            pos = center_of(hits[0])
            if not pos:
                raise RuntimeError("Contacts card lacks rectangle: " + name)
            self.check(self.c.click(*pos))
            return
        if len(self.matches(ns, "AXStaticText", name)) == 1:
            self.click("AXStaticText", name)
        else:
            self.click("AXStaticText", hits[0]["id"], field="id")

    def contact_drag(self, name, group):
        ns = self.nodes()
        source = self.matches(self.contact_nodes(ns), "AXStaticText", name)
        source = list({n["id"]: n for n in source}.values())
        target = self.matches(ns, "AXTextField", group)
        if len(source) != 1 or len(target) != 1:
            raise RuntimeError("Ambiguous contact drag source/destination")
        self.check(self.c.drag_drop(self.last["observation_id"], source[0]["id"], target[0]["id"]))

    def set(self, role, text, value, field=None):
        n = self.one(role, text, field)
        self.check(self.c.elem_act(self.last["observation_id"], n["id"], "set_value", value=value))

    def key(self, key, *mods):
        self.check(self.c.press_key(key, modifiers=list(mods)))

    def type(self, text):
        self.check(self.c.type_text(text))

    def menu(self, bar, *items):
        self.press("AXMenuBarItem", bar)
        trail = []
        for item in items:
            ns = self.nodes()
            roots = self.matches(ns, "AXMenuBarItem", bar)
            if len(roots) != 1:
                raise RuntimeError("Menu bar missing/ambiguous: " + bar)
            root = roots[0]
            # Re-resolve the complete path after every action; AX IDs expire.
            for previous in trail:
                menus = [n for n in ns if n.get("parent_id") == root["id"] and n["role"] == "AXMenu"]
                if len(menus) != 1:
                    raise RuntimeError("Menu contents unavailable")
                parents = {n["id"] for n in menus}
                hits = self.matches([n for n in ns if n.get("parent_id") in parents], "AXMenuItem", previous)
                if len(hits) != 1:
                    raise RuntimeError("Menu path ambiguous: " + previous)
                root = hits[0]
            menus = [n for n in ns if n.get("parent_id") == root["id"] and n["role"] == "AXMenu"]
            if len(menus) != 1:
                raise RuntimeError("Menu contents unavailable")
            children = [n for n in ns if n.get("parent_id") == menus[0]["id"]]
            hits = self.matches(children, "AXMenuItem", item)
            if not hits and bar == "Window":
                hits = self.matches(children, "AXMenuItem", item + "…")
            if len(hits) != 1:
                raise RuntimeError("Menu item missing/ambiguous: " + item)
            trail.append(hits[0]["title"])
            self.check(self.c.elem_act(self.last["observation_id"], hits[0]["id"]))

    def open(self, path):
        self.check(self.c.open_file(path))

    def editor(self, text=None):
        n = self.one("AXTextArea")
        if text is not None:
            self.check(self.c.elem_act(self.last["observation_id"], n["id"], "set_value", value=text))
            return
        oid = self.last["observation_id"]
        start = 0
        parts = []
        for _ in range(100):
            r = self.check(self.c.read_text(oid, n["id"], start=start, length=4000))
            parts.append(r["text"])
            nxt = r.get("next_start")
            if nxt is None:
                return "".join(parts)
            if nxt <= start:
                raise RuntimeError("Non-progressing text read")
            start = nxt
        raise RuntimeError("Editor read incomplete")

    def drag(self, source_role, source, target_role, target):
        ns = self.nodes()
        a = self.matches(ns, source_role, source)
        b = self.matches(ns, target_role, target)
        if len(a) != 1 or len(b) != 1:
            raise RuntimeError("Ambiguous drag source/destination")
        self.check(self.c.drag_drop(self.last["observation_id"], a[0]["id"], b[0]["id"]))

    def panel_path(self, path):
        time.sleep(0.8)
        hits = []
        for _ in range(3):
            self.key("g", "cmd", "shift")
            time.sleep(0.5)
            ns = self.nodes()
            hits = [n for n in ns if n["role"] in ("AXTextField", "AXComboBox") and n.get("focused")]
            if len(hits) == 1:
                break
            time.sleep(0.5)
        if len(hits) != 1:
            raise RuntimeError("Go to folder field missing/ambiguous")
        self.check(self.c.elem_act(self.last["observation_id"], hits[0]["id"], "set_value", value=path))
        self.key("return")

    def save_panel(self, path, button="Save"):
        self.panel_path(str(Path(path).parent))
        ns = self.nodes()
        # The native expanded save sheet exposes three direct text fields:
        # filename, tag editor, and search. The filename has no AX title or
        # description; its label is a separate AXStaticText on the same row.
        panels = [n for n in ns if n["role"] in ("AXSheet", "AXDialog") or n.get("subrole") == "AXDialog"]
        eligible = []
        for panel in panels:
            children = subtree(ns, panel["id"])
            if not any(n["role"] == "AXButton" and n.get("title") == button for n in children):
                continue
            fields = [
                n for n in children if n["role"] == "AXTextField" and n.get("description") != "tag editor"
            ]
            named = [
                n
                for n in fields
                if n.get("title") in ("Save As:", "Name:")
                or n.get("description") in ("Save As:", "Save As", "Name:")
            ]
            labels = [
                n
                for n in children
                if n["role"] == "AXStaticText"
                and n.get("value") in ("Save As:", "Name:")
                and n.get("parent_id") == panel["id"]
            ]

            def same_row(field, label):
                a = field.get("bounds") or {}
                b = label.get("bounds") or {}
                if not all(
                    isinstance(a.get(k), (int, float)) for k in ("x", "y", "width", "height")
                ) or not all(isinstance(b.get(k), (int, float)) for k in ("x", "y", "width", "height")):
                    return False
                if a["width"] <= 0 or a["height"] <= 0 or b["width"] <= 0 or b["height"] <= 0:
                    return False
                ay = a["y"] + a["height"] / 2
                by = b["y"] + b["height"] / 2
                visible = field.get("visibility") or {}
                return (
                    field.get("parent_id") == panel["id"]
                    and a["x"] >= b["x"] + b["width"]
                    and abs(ay - by) <= max(a["height"], b["height"]) / 2
                    and visible.get("main_display_intersection") != "empty"
                    and visible.get("ax_hidden") is not True
                )

            labeled = [n for n in fields if any(same_row(n, label) for label in labels)]
            chosen = labeled if labels else (named or fields)
            if len(chosen) == 1:
                eligible.append(chosen[0])
        hits = list({n["id"]: n for n in eligible}.values())
        if len(hits) != 1:
            raise RuntimeError(f"Save filename field not unique: panels={len(panels)} candidates={len(hits)}")
        self.check(
            self.c.elem_act(self.last["observation_id"], hits[0]["id"], "set_value", value=Path(path).name)
        )
        self.press("AXButton", button)

    def set_dialog_field(self, value):
        ns = self.nodes()
        roots = [n for n in ns if n["role"] in ("AXSheet", "AXDialog") or n.get("subrole") == "AXDialog"]
        ids = {n["id"] for root in roots for n in subtree(ns, root["id"])}
        fields = [n for n in ns if n["role"] == "AXTextField" and n["id"] in ids]
        if len(fields) != 1:
            raise RuntimeError("Dialog text field missing/ambiguous")
        self.check(self.c.elem_act(self.last["observation_id"], fields[0]["id"], "set_value", value=value))

    def menu_marks(self, bar):
        # The public AX tree does not include MarkChar; read this single AX property
        # for the same named menu. This is grading/setup only, never model feedback.
        self.press("AXMenuBarItem", bar)
        import ApplicationServices as AS

        root = AS.AXUIElementCreateApplication(self.c.svc.backend.frontmost()["pid"])

        def get(el, k):
            rc, v = AS.AXUIElementCopyAttributeValue(el, k, None)
            if rc in (-25205, -25212):
                return None
            if rc:
                raise RuntimeError(f"{k}: AX error {rc}")
            return v

        bars = get(get(root, "AXMenuBar"), "AXChildren") or []
        hit = [x for x in bars if get(x, "AXTitle") == bar]
        if len(hit) != 1:
            raise RuntimeError("Menu not unique")
        children = get(hit[0], "AXChildren") or []
        if len(children) != 1:
            raise RuntimeError("Menu contents unavailable")
        result = [
            dict(title=str(get(x, "AXTitle") or ""), mark=str(get(x, "AXMenuItemMarkChar") or ""))
            for x in (get(children[0], "AXChildren") or [])
        ]
        self.key("escape")
        return result

    def assert_no_editor_dialog(self):
        ns = self.nodes()
        if any(
            n["role"] in ("AXSheet", "AXPopover", "AXDialog") or n.get("subrole") == "AXDialog" for n in ns
        ):
            raise RuntimeError("Uncommitted dialog: auditing may submit changes")
        # Native TextEdit edited state is checked against saved bytes by collector.

    def optional_button(self, title):
        if self.matches(self.nodes(), "AXButton", title):
            self.press("AXButton", title)

    def list_select(self, name, *, source=False):
        ns = self.nodes()
        if self.app == "contacts" and self.collecting:
            side = contact_sidebar(ns)
            role = "AXStaticText" if source else "AXTextField"
            hits = self.matches(side, role, name, "value")
            if not hits and not source and name != "All Contacts":
                role = "AXStaticText"
                hits = self.matches(side, role, name, "value")
            if len(hits) != 1:
                raise RuntimeError("List not uniquely exposed in sidebar: " + name)
            pos = center_of(hits[0])
            if not pos:
                raise RuntimeError("Contacts list lacks rectangle: " + name)
            self.check(self.c.click(*pos))
            # Match the reference workflow's selected-row proof. Reacquire
            # IDs after the click before attributing any group membership.
            ns = self.nodes()
            side = contact_sidebar(ns)
            if source:
                # The Help menu also has a search field. Use the card pane only.
                def search(tree):
                    scopes = {}
                    for p in tree:
                        if p["role"] != "AXSplitGroup":
                            continue
                        scope = subtree(tree, p["id"])
                        if any(
                            n["role"] in ("AXOutline", "AXTable")
                            and "Contact List" in (n.get("title"), n.get("description"), n.get("value"))
                            for n in scope
                        ):
                            scopes[p["id"]] = scope
                    # Exclude every ancestor of a more specific card pane.
                    panes = [
                        pid
                        for pid, scope in scopes.items()
                        if not any(n["id"] != pid and n["id"] in scopes for n in scope)
                    ]
                    if len(panes) != 1:
                        raise RuntimeError("Contacts search missing/ambiguous")
                    fields = [
                        n
                        for n in tree
                        if n.get("parent_id") == panes[0]
                        and n["role"] == "AXTextField"
                        and n.get("subrole") == "AXSearchField"
                    ]
                    if len(fields) != 1:
                        raise RuntimeError("Contacts search missing/ambiguous")
                    field = fields[0]
                    val = field.get("value")
                    cc = field.get("character_count")
                    # In-process PyObjC counts can be int subclasses. AX counts UTF-16 units.
                    if cc is not None and not (isinstance(cc, int) and not isinstance(cc, bool) and cc >= 0):
                        raise RuntimeError("Contacts search unreadable")
                    if val is None:
                        readable = cc == 0
                    elif isinstance(val, str):
                        try:
                            utf16_len = len(val.encode("utf-16-le")) // 2
                        except UnicodeEncodeError:
                            raise RuntimeError("Contacts search unreadable")
                        readable = cc is None or cc == utf16_len
                    else:
                        readable = False
                    if not readable:
                        raise RuntimeError("Contacts search unreadable")
                    return field

                field = search(ns)
                if field.get("value"):
                    clear = [
                        n
                        for n in ns
                        if n.get("parent_id") == field["id"]
                        and n["role"] == "AXButton"
                        and n.get("description") == "cancel"
                    ]
                    if (
                        len(clear) != 1
                        or clear[0].get("enabled") is not True
                        or "AXPress" not in (clear[0].get("actions") or [])
                    ):
                        raise RuntimeError("Contacts search cancel unavailable")
                    self.check(self.c.elem_act(self.last["observation_id"], clear[0]["id"]))
                    ns = self.nodes()
                    side = contact_sidebar(ns)
                    after = search(ns)
                    if after.get("value"):
                        raise RuntimeError("Contacts search still active")
            selected = [n for n in side if n["role"] == "AXRow" and n.get("selected") is True]
            if (
                len(selected) != 1
                or len(self.matches(subtree(side, selected[0]["id"]), role, name, "value")) != 1
            ):
                raise RuntimeError("Contacts sidebar selection unconfirmed: " + name)
            return ns
        if self.app != "apple_notes":
            for role in ("AXTextField", "AXStaticText"):
                if len(self.matches(ns, role, name)) == 1:
                    self.click(role, name)
                    return
            raise RuntimeError("List not uniquely exposed: " + name)
        if self.collecting:
            scoped = notes_sidebar(ns)
        else:
            outlines = [n for n in ns if n["role"] == "AXOutline"]
            if len(outlines) != 1:
                raise RuntimeError("Notes sidebar outline missing/ambiguous")
            scoped = subtree(ns, outlines[0]["id"])
        for role in ("AXTextField", "AXStaticText"):
            hits = self.matches(scoped, role, name)
            if len(hits) == 1:
                pos = center_of(hits[0])
                if not pos:
                    raise RuntimeError("Notes folder lacks rectangle: " + name)
                self.check(self.c.click(*pos))
                return
            if len(hits) > 1:
                break
        raise RuntimeError("List not uniquely exposed in sidebar: " + name)

    def note_select(self, name):
        ns = self.nodes()
        tables = [n for n in ns if n["role"] == "AXTable" and n.get("description") == "My Notes"]
        if len(tables) != 1:
            raise RuntimeError("Notes table missing/ambiguous")
        hits = self.matches(subtree(ns, tables[0]["id"]), "AXStaticText", name)
        if len(hits) != 1:
            raise RuntimeError("Note title not unique in table: " + name)
        pos = center_of(hits[0])
        if not pos:
            raise RuntimeError("Note title lacks rectangle: " + name)
        self.check(self.c.click(*pos))
