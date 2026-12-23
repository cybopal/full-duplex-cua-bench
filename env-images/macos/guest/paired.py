"""Compose two same-application fixture plans on one fresh desktop."""
from copy import deepcopy
import json


def merge_notes(primary, secondary):
    """The second Notes verifier must see the union of both initial inventories."""
    if not primary["account"] or primary["account"] != secondary["account"]:
        raise ValueError("incompatible Notes accounts")
    initial = {}
    for name, keys in (("groups", ("name",)), ("items", ("folder", "title"))):
        entries = {}
        for config in (secondary, primary):
            for entry in config["initial"][name]:
                key = tuple(entry[k] for k in keys)
                if entries.setdefault(key, entry) != entry:
                    raise ValueError("conflicting Notes setup")
        initial[name] = list(entries.values())
    primary["initial"] = initial
    for action in primary["actions"]:
        if action["action"] == "notes.verify_initial":
            action["params"]["initial"] = initial


def phases(primary, secondary):
    """Set up the secondary task first so the desktop opens on the primary task."""
    if primary["app"] != secondary["app"]:
        raise ValueError("expected two tasks for the same application")
    secondary, primary = deepcopy((secondary, primary))
    app = primary["app"]
    if app == "apple_notes":
        def config(task):
            step, = [s for s in task["setup"] if s["type"] == "application"]
            return step["data"]
        merge_notes(config(primary), config(secondary))
    if app in ("code", "notes"):
        # Both resets precede both uploads. Shared fixture paths are installed once.
        uploads = {}
        for task in (secondary, primary):
            steps = task["setup"]
            start = next(i for i, step in enumerate(steps) if step["type"] == "file")
            yield dict(task, setup=steps[:start])
            task["setup"] = []
            for step in steps[start:]:
                if step["type"] == "file" and step["path"] in uploads:
                    if uploads[step["path"]] != step["sha256"]:
                        raise ValueError("conflicting file fixtures")
                    continue
                if step["type"] == "file":
                    uploads[step["path"]] = step["sha256"]
                task["setup"].append(step)
    created = set()
    for task in (secondary, primary):
        for step in task["setup"]:
            if step["type"] != "gui":
                continue
            actions = []
            for action in step["actions"]:
                if action["op"] in ("sticky_new", "clock_alarm", "clock_city", "notes_new", "notes_folder"):
                    key = json.dumps(action, sort_keys=True)
                    if key in created:
                        continue
                    created.add(key)
                actions.append(action)
            step["actions"] = actions
        yield task
