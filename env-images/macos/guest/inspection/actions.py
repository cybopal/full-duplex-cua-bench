"""Application setup via the inspection accessibility client."""

import time
import uuid
from .ui import UI
from .detailed_ui import UI as DetailedUI


def sticky_new(ui, text, floating=False):
    ui.key("n", "cmd")
    ui.editor(text)
    marks = {m["title"]: m["mark"] for m in ui.menu_marks("Window")}
    if "Float on Top" not in marks or "Translucent" not in marks:
        raise RuntimeError("Sticky properties unavailable")
    if bool(marks["Float on Top"]) != floating:
        ui.menu("Window", "Float on Top")
    if marks["Translucent"]:
        ui.menu("Window", "Translucent")
    ui.menu("Color", "Yellow")


def sticky_delete(ui, title):
    ui.menu("Window", title)
    ui.key("w", "cmd")
    ui.press("AXButton", "Delete Note")


def sticky_prepare(ui):
    welcome = {"It’s easy to customize your notes.…", "Make a note of it!…"}
    titles = [m["title"] for m in ui.menu_marks("Window") if m["title"] in welcome]
    if len(titles) != len(set(titles)):
        raise RuntimeError("Welcome note titles ambiguous")
    for title in titles:
        sticky_delete(ui, title)


def clock_settle(ui):
    from copy import deepcopy

    fields = ("role", "subrole", "title", "description", "value", "enabled", "bounds")
    previous = None
    for attempt in range(20):
        signature = deepcopy(tuple((tuple((n.get(field) for field in fields)) for n in ui.nodes())))
        if signature == previous:
            return
        previous = signature
        if attempt < 19:
            time.sleep(0.5)
    raise RuntimeError("Clock UI did not settle after 20 observations")


def clock_city(ui, name, titles, regions):
    ui.press("AXRadioButton", "World Clock")
    clock_add(ui, "Add a clock")
    ui.click("AXTextField", "Search")
    ui.type(name)
    ns = ui.nodes()
    candidates = [
        n
        for n in ns
        if n.get("role") in ("AXStaticText", "AXButton", "AXCell")
        and any((n.get(k) in titles for k in ("value", "title", "description")))
    ]
    if not candidates:
        if not any((any((n.get(k) in regions for k in ("value", "title", "description"))) for n in ns)):
            raise RuntimeError("City country not exposed")
        candidates = [
            n
            for n in ns
            if n.get("role") in ("AXStaticText", "AXButton")
            and name in (n.get("value"), n.get("title"), n.get("description"))
        ]
    if len(candidates) != 1:
        raise RuntimeError("City search ambiguous")
    from .ax_client import center_of

    ui.check(ui.c.click(*center_of(candidates[0])))


def clock_add(ui, description):
    ns = ui.nodes()
    hits = ui.matches(ns, "AXMenuButton", description)
    if not hits:
        toolbars = {n["id"] for n in ns if n["role"] == "AXToolbar"}
        hits = [
            n
            for n in ns
            if n["role"] == "AXMenuButton" and n.get("parent_id") in toolbars and (not n.get("description"))
        ]
    if len(hits) != 1:
        raise RuntimeError("Clock add control missing/ambiguous")
    ui.check(ui.c.elem_act(ui.last["observation_id"], hits[0]["id"]))


def flag(value):
    if value in (1, "1", True):
        return True
    if value in (0, "0", False):
        return False
    raise RuntimeError("Unknown native boolean state")


def alarm_open(ui, label):
    ui.press("AXRadioButton", "Alarms")
    ns = ui.nodes()
    hit = [
        n for n in ns if n.get("role") == "AXStaticText" and label in (n.get("value"), n.get("description"))
    ]
    if len(hit) != 1:
        raise RuntimeError("Alarm label missing/ambiguous")
    ui.check(ui.c.elem_act(ui.last["observation_id"], hit[0]["id"]))


def day_controls(ui):
    ns = ui.nodes()
    days = [n for n in ns if n["role"] == "AXCheckBox" and n.get("title") in ("S", "M", "T", "W", "F")]
    days.sort(key=lambda n: n["bounds"]["x"])
    if [n.get("title") for n in days] != list("SMTWTFS"):
        raise RuntimeError("Seven weekday controls unavailable")
    return days


def alarm_fill(ui, label, hour, minute, days):
    ui.click("AXDateTimeArea")
    ui.key("left")
    ui.key("left")
    ui.type(str(hour % 12 or 12))
    ui.key("right")
    ui.type(f"{minute:02d}")
    ampm = "AM" if hour < 12 else "PM"
    radio = ui.one("AXRadioButton", ampm)
    if radio.get("value") is None:
        ui.check(ui.c.elem_act(ui.last["observation_id"], radio["id"], "select"))
    elif not flag(radio["value"]):
        ui.click("AXRadioButton", ampm)
    ui.set_dialog_field(label)
    repeat = ui.one("AXCheckBox", "Repeat:")
    if flag(repeat.get("value")) != bool(days):
        ui.press("AXCheckBox", "Repeat:")
    for idx, day in enumerate(["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]):
        n = day_controls(ui)[idx]
        if flag(n.get("value")) != (day in days):
            ui.check(ui.c.elem_act(ui.last["observation_id"], n["id"]))
    ui.press("AXButton", "Save")


def clock_alarm(ui, label, hour, minute, days, enabled=True, existing=False):
    ui.press("AXRadioButton", "Alarms")
    if existing:
        alarm_open(ui, label)
    else:
        clock_add(ui, "Add an alarm")
    alarm_fill(ui, label, hour, minute, days)
    if not enabled:
        clock_toggle(ui, label, False)


def clock_toggle(ui, label, enabled):
    ui.press("AXRadioButton", "Alarms")
    ns = ui.nodes()
    labels = [
        n for n in ns if n.get("role") == "AXStaticText" and label in (n.get("value"), n.get("description"))
    ]
    if len(labels) != 1:
        raise RuntimeError("Alarm label missing")
    parent = labels[0].get("parent_id")
    ids = {parent}
    for _ in range(5):
        ids.update((n["id"] for n in ns if n.get("parent_id") in ids))
    hits = [n for n in ns if n["role"] in ("AXCheckBox", "AXSwitch") and n["id"] in ids]
    if len(hits) != 1 or hits[0].get("value") not in (0, 1, False, True, "0", "1"):
        raise RuntimeError("Alarm switch ambiguous")
    if flag(hits[0]["value"]) != enabled:
        ui.check(ui.c.elem_act(ui.last["observation_id"], hits[0]["id"]))


def contacts_list(ui, name):
    ui.menu("File", "New List")
    ui.type(name)
    ui.key("return")


def contacts_add(ui, name, group):
    ui.list_select("All Contacts")
    ui.contact_drag(name, group)


def _wait_node(ui, role, text, attempts=4):
    for attempt in range(attempts):
        hits = ui.matches(ui.nodes(), role, text)
        if len(hits) > 1:
            raise RuntimeError(f"Ambiguous {role}/{text}")
        if hits:
            return hits[0]
        if attempt < attempts - 1:
            time.sleep(0.4)
    raise RuntimeError(f"Expected one {role}/{text}, found 0 after waiting")


def import_file(ui, path):
    from .ax_client import center_of

    ui.menu("File", "Import…")
    ui.panel_path(path)
    time.sleep(0.4)
    confirmed = False
    for attempt in range(4):
        try:
            ns = ui.nodes()
        except RuntimeError as exc:
            if (
                str(exc)
                not in (
                    "AX tree truncated: read errors {'attribute_-25204_AXFocusedUIElement': 1}",
                    "AX tree truncated: read errors {'attribute_-25202_AXFocusedUIElement': 1}",
                )
                or attempt == 3
            ):
                raise
            time.sleep(0.4)
            continue
        for title in ("Open", "Import"):
            hits = ui.matches(ns, "AXButton", title)
            if len(hits) > 1:
                raise RuntimeError("Import confirmation ambiguous")
            if len(hits) == 1:
                r = ui.c.elem_act(ui.last["observation_id"], hits[0]["id"])
                if not r.get("ok") and (r.get("error") or {}).get("code") == "AX_ACTION_FAILED":
                    ui.trace.append(r)
                    pos = center_of(_wait_node(ui, "AXButton", title))
                    if pos:
                        r = ui.c.click(*pos)
                ui.check(r)
                confirmed = True
                break
        if confirmed:
            break
        time.sleep(0.4)
    if not confirmed:
        raise RuntimeError("Import confirmation missing")
    ui.optional_button("Add")


ACTIONS = {
    "contacts": {"contacts_list": contacts_list, "contacts_add": contacts_add, "import_file": import_file},
    "stickies": {"sticky_new": sticky_new, "sticky_prepare": sticky_prepare},
    "clock": {"clock_settle": clock_settle, "clock_city": clock_city, "clock_alarm": clock_alarm},
}


def prepare(config, root, actions):
    app = config["app"]
    catalog = ACTIONS[app]
    if any(a["op"] not in catalog or not isinstance(a["args"], list) for a in actions):
        raise ValueError("invalid application action")
    root.mkdir(parents=True, exist_ok=True)
    factory = DetailedUI if config.get("batch5") or config.get("batch6") else UI
    ui = factory(app, str(root / f"actions-setup-{uuid.uuid4()}.jsonl"))
    ui.activate()
    for action in actions:
        catalog[action["op"]](ui, *action["args"])
