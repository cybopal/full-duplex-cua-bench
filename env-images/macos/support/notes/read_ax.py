"""Notes AX observations using common reads, within one timed worker."""

import sys
import time
from common.ax_worker import (
    NativeAX,
    one,
    walk,
    UNREADABLE,
    attribute_matches,
    read_attributes,
    assert_no_dialogs,
)
from common.core import ActionError, dumps, read_json, require, verify_equal
from common.normalize import notes_plaintext
from common.ui import DIALOGS
from notes.model import diagnosed, error_detail


def sidebar_label(role, value):
    return role == "AXTextField" or (role == "AXStaticText" and value in ("Notes", "Recently Deleted"))


def marker_values(ax, root):
    """Do not use editor/sidebar/list task text as a startup marker."""
    role = ax.attr(root, "AXRole")
    if role in ("AXOutline", "AXTable", "AXTextArea", "AXTextField"):
        return
    fields = (
        ("AXTitle",)
        if role in ("AXWindow", "AXSheet", "AXDialog")
        else ("AXValue",)
        if role == "AXStaticText"
        else ()
    )
    for field in fields:
        value = ax.attr(root, field)
        if value is UNREADABLE:
            one([], "dialog.marker", ax)
        yield value
    for child in ax.attr(root, "AXChildren") or []:
        yield from marker_values(ax, child)


def no_dialogs_in_sample(ax, windows):
    # Use the same observed windows for the common complete-tree proof.
    class Sample:
        root = ax.root

        @property
        def unreadable(self):
            return getattr(ax, "unreadable", [])

        def attr(self, node, name):
            return windows if node is self.root and name == "AXWindows" else ax.attr(node, name)

    return assert_no_dialogs(Sample())


def press_startup(ax, q):
    require(
        (q.get("bundle_id"), q.get("marker"), q.get("button")) in DIALOGS.values(),
        "dialog.scope",
        "exact Notes startup marker/button",
        code="SCOPE_VIOLATION",
    )
    windows = list(ax.attr(ax.root, "AXWindows"))
    sheets = [n for w in windows for n in walk(ax, w) if attribute_matches(ax, n, "AXRole", "AXSheet")]
    matches = lambda n: q["marker"] in marker_values(ax, n)
    root = one([s for s in sheets if matches(s)] or [w for w in windows if matches(w)], "dialog.locate", ax)
    buttons = [
        n
        for n in walk(ax, root)
        if attribute_matches(ax, n, "AXRole", "AXButton") and attribute_matches(ax, n, "AXTitle", q["button"])
    ]
    button = one(buttons, "dialog.button", ax)
    enabled = ax.attr(button, "AXEnabled")
    if enabled is UNREADABLE:
        one([], "dialog.enabled", ax)
    require(bool(enabled), "dialog.enabled", True, False, code="AX_DISABLED")
    ax.press(button)
    return {"pressed": True}


@diagnosed
def execute(q, factory=NativeAX, pause=time.sleep):
    ax = factory("com.apple.Notes")
    try:
        result = observe_operation(q, ax, pause)
        result["unreadable"] = list(getattr(ax, "unreadable", []))
        return result
    except ActionError as exc:
        diag = exc.detail.setdefault("diag", {})
        diag["unreadable"] = list(getattr(ax, "unreadable", []))
        raise


def observe_operation(q, ax, pause):
    def attr(n, k):
        return ax.attr(n, k)

    def matches(n, k, v):
        return attribute_matches(ax, n, k, v)

    def role(n):
        return attr(n, "AXRole")

    def unique(rows, step="ax.attribute"):
        return one(rows, step, ax)

    def text_value(n, key):
        values = read_attributes(ax, n, (key,))["values"]
        return unique([values[key]] if key in values and isinstance(values[key], str) else [], "ax." + key)

    def labels(row):
        return [
            v for n in walk(ax, row) if role(n) == "AXStaticText" for v in [text_value(n, "AXValue")] if v
        ]

    def observe():
        windows = list(ax.attr(ax.root, "AXWindows"))
        return windows, [(w, list(walk(ax, w))) for w in windows]

    def main_rows(rows):
        return any(role(n) == "AXOutline" for n in rows) and any(
            role(n) == "AXTable" and matches(n, "AXDescription", "My Notes") for n in rows
        )

    if q["op"] == "dismiss_dialog":
        return press_startup(ax, q)
    if q["op"] == "dialog":
        require(q["dialog"] in DIALOGS, "dialog.scope", "named first-run dialog", code="SCOPE_VIOLATION")
        marker = DIALOGS[q["dialog"]][1]

        def sample():
            windows, trees = observe()
            if not windows:
                unique([], "dialog.window")
            markers = [v for w in windows for v in marker_values(ax, w)]
            if marker in markers:
                return True
            successor = q["dialog"] == "notes_welcome" and "Turn On iCloud" in markers
            if not successor:
                no_dialogs_in_sample(ax, windows)
                # The v1p2 main list is valid with its folder sidebar collapsed.
                # Only absence proof uses this identity; selection/collection
                # still require the outline and all their original readbacks.
                main, rows = unique(
                    [
                        (w, rows)
                        for w, rows in trees
                        if matches(w, "AXTitle", "Notes")
                        and any(
                            role(n) == "AXTable" and matches(n, "AXDescription", "My Notes") for n in rows
                        )
                    ],
                    "dialog.main_list",
                )
                unique(
                    [n for n in rows if role(n) == "AXTable" and matches(n, "AXDescription", "My Notes")],
                    "dialog.main_table",
                )
                unique([True] if "Welcome to Notes" not in markers else [], "dialog.welcome_absent")
            return False

        # Fixed independent samples, not retries; any error exits immediately.
        pause(1.0)
        first = sample()
        pause(0.5)
        second = sample()
        require(first == second, "dialog.stable", first, second, code="AX_STATE_UNSTABLE")
        return dict(dialog=q["dialog"], present=second)
    windows, trees = observe()
    no_dialogs_in_sample(ax, windows)
    if q["op"] == "buffers":
        editors = []
        for w, rows in trees:
            areas = [n for n in rows if role(n) == "AXTextArea"]
            if not areas:
                continue
            editor = unique(areas)
            if main_rows(rows):
                candidates = [n for n in q["notes"] if n["id"] in q["selection"]]
                if len(candidates) != 1:
                    table = unique(
                        [n for n in rows if role(n) == "AXTable" and matches(n, "AXDescription", "My Notes")]
                    )
                    selected = list(ax.attr(table, "AXSelectedRows"))
                    focused = [r for r in selected if matches(r, "AXFocused", True)]
                    row = unique(focused or selected)
                    titles = labels(row)
                    unique([titles[0]] if titles else [], "ax.selected_title")
                    candidates = [n for n in candidates if n["name"] == titles[0]]
            else:
                candidates = [n for n in q["notes"] if matches(w, "AXTitle", n["name"])]
            n = unique(candidates, "collect.buffer_identity")
            editors.append(dict(id=n["id"], plaintext=text_value(editor, "AXValue")))
        return {"editors": editors}
    wins = [text_value(w, "AXTitle") for w in windows]
    _, nodes = unique([(w, rows) for w, rows in trees if main_rows(rows)])
    outline = unique([n for n in nodes if role(n) == "AXOutline"])
    table = unique([n for n in nodes if role(n) == "AXTable" and matches(n, "AXDescription", "My Notes")])
    selected_folder = unique(list(ax.attr(outline, "AXSelectedRows")))
    folder_names = [
        q["folder"]
        for n in walk(ax, selected_folder)
        if sidebar_label(role(n), q["folder"]) and matches(n, "AXValue", q["folder"])
    ]
    unique(folder_names, "ax.selected_folder")
    verify_equal([q["folder"]], folder_names, "ax.selected_folder")
    row = unique(list(ax.attr(table, "AXSelectedRows")))
    titles = labels(row)
    unique([titles[0]] if titles else [], "ax.selected_note")
    verify_equal(q["title"], titles[0], "ax.selected_title")
    editor = unique([n for n in nodes if role(n) == "AXTextArea"])
    plaintext = text_value(editor, "AXValue")
    text = notes_plaintext(plaintext)
    bar = ax.attr(ax.root, "AXMenuBar")
    file = unique([n for n in ax.attr(bar, "AXChildren") if matches(n, "AXTitle", "File")], "menu.locate")
    menu = unique([n for n in ax.attr(file, "AXChildren") if role(n) == "AXMenu"], "menu.submenu")
    menu_items = ax.attr(menu, "AXChildren")
    names = [attr(n, "AXTitle") for n in menu_items]
    pins = [x for x in names if x in ("Pin Note", "Unpin Note")]
    # Existing trash exception requires readable menu titles; unknown is not absent.
    if q["folder"] == "Recently Deleted" and not pins and all(x is not UNREADABLE for x in names):
        pinned = False
    else:
        pinned = unique(pins, "menu.locate") == "Unpin Note"
    result = dict(
        folder=folder_names[0],
        title=titles[0],
        text=text,
        pinned=pinned,
        windows=wins,
        dialogs=[],
        panels=["folders", "notes", "editor"],
    )
    if q["op"] == "collect_selected":
        result["plaintext"] = plaintext
    return result


if __name__ == "__main__":
    try:
        print(dumps(dict(ok=True, result=execute(read_json(sys.argv[1])))))
    except Exception as exc:
        print(dumps(dict(ok=False, error=error_detail(exc))))
