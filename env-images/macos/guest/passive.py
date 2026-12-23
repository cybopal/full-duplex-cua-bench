"""Read a stable snapshot during a trial without activating or modifying an application."""
import re
import time


def clock_nodes(deadline):
    import ApplicationServices as ax
    from AppKit import NSRunningApplication

    app, = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.clock")
    root = ax.AXUIElementCreateApplication(app.processIdentifier())
    ax.AXUIElementSetMessagingTimeout(root, .12)

    def read(node, key, optional=False):
        if time.monotonic() >= deadline:
            raise TimeoutError("Clock AX deadline")
        error, value = ax.AXUIElementCopyAttributeValue(node, "AX" + key, None)
        if error and not (optional and error in (-25205, -25212)):
            raise ValueError("incomplete Clock AX read")
        return value

    window, = read(root, "Windows")
    nodes = []

    def visit(node):
        if len(nodes) >= 256:
            raise ValueError("Clock AX node limit")
        row = {"role": str(read(node, "Role"))}
        for key in ("Subrole", "Title", "Description", "Value"):
            value = read(node, key, optional=True)
            if value is not None:
                row[key.lower()] = value if isinstance(value, (str, int, float)) else re.sub(
                    r"0x[0-9a-fA-F]+", "0x", str(value))
        nodes.append(row)
        for child in read(node, "Children", optional=True) or ():
            visit(child)

    visit(window)
    return nodes


def cities(nodes):
    """Only the unobscured World Clock view provides evidence."""
    if any(n["role"] in ("AXSheet", "AXDialog", "AXPopover", "AXScrollBar") or n.get("subrole") == "AXDialog"
           or n.get("truncated") for n in nodes) or sum(n["role"] == "AXWindow" for n in nodes) != 1:
        raise ValueError("incomplete World Clock window")
    selected, = [n for n in nodes if n["role"] == "AXRadioButton" and n.get("value") in (1, "1")]
    if selected.get("description", selected.get("title")) != "World Clock":
        raise ValueError("World Clock hidden")
    names = []
    for node in nodes:
        text = node.get("description") or node.get("value")
        if node["role"] == "AXStaticText" and isinstance(text, str) and ", Sunrise:" in text and ", Sunset:" in text:
            names.append(text.split(",", 1)[0])
    if not names or len(names) != len(set(names)):
        raise ValueError("ambiguous World Clock cards")
    return names


def sample(task):
    config = task["collect"]
    if task["app"] == "finder":
        from .finder import collect

        result = collect({"workspace": config["workspace"]})
        if result["collect_ok"] and result["workspace_exists"]:
            return {"files": result["files"]}
    elif task["app"] == "clock":
        from .inspection.runtime import files

        deadline = time.monotonic() + 2
        nodes = clock_nodes(deadline)
        if nodes == clock_nodes(deadline):
            return {"cities": cities(nodes), "files": files(config["roots"])}
    raise ValueError("incomplete state sample")
