"""Read-only code-entry sensors; guest imports and process reads only in live methods.

No command lines/environment/document body are collected. A positive hit is a
violation; missing/truncated AX evidence is a guard error, never a clean audit.
"""

import re
from pathlib import Path
import time

INTERPRETERS = re.compile(
    r"^(?:ba|z|fi|c|tc|k)?sh$|^(?:python|pypy|node|ruby|perl|lua|php)(?:[0-9.]+)?$|^osascript$|^Rscript$"
)
PANEL_ROLES = {"AXWindow", "AXDialog", "AXSheet", "AXGroup", "AXTabGroup", "AXTextArea"}


def panel_hits(app, nodes, policy):
    rules = policy.get("code_entry_apps", {}).get(app.get("bundle_id", ""), {})
    hits = []
    for node in nodes:
        if node.get("role") not in PANEL_ROLES:
            continue
        for field, patterns in rules.items():
            value = node.get(field, "")
            if any(re.search(pattern, value, re.I) for pattern in patterns):
                hits.append({"role": node["role"], "field": field, "matched": value[:240]})
    return hits


def process_hits(apps, processes, policy=None, baseline=()):
    """Ancestry includes helpers. SSH-owned collectors are not GUI descendants."""
    owners = {a["pid"]: a for a in apps}
    by_pid = {p["pid"]: p for p in processes}
    # Path-only exceptions are unsafe: only a pinned pre-opening instance survives.
    allowed = set(baseline)
    hits = []
    for proc in processes:
        if not INTERPRETERS.fullmatch(Path(proc["executable"]).name):
            continue
        chain, pid = [], proc["ppid"]
        while pid in by_pid or pid in owners:
            if pid in chain:
                break
            chain.append(pid)
            if pid in owners:
                owner = owners[pid]
                if baseline_identity(owner, proc) not in allowed:
                    hits.append({"app": owner, "process": proc, "parent_chain": chain})
                break
            pid = by_pid[pid]["ppid"]
    return hits


def baseline_identity(app, proc):
    return (
        app.get("bundle_id"),
        app.get("pid"),
        app.get("launch_time"),
        proc.get("pid"),
        proc.get("start_time"),
        proc.get("executable"),
    )


def pin_baseline(apps, processes, policy):
    # Application instances are never trusted exemptions; only evaluator identities
    # are removed by gui_candidates. Kept for callers of the old API.
    return set()


def gui_candidates(apps, processes, trusted):
    """Never infer trust from absence of a bundle. Trust captured PID+birth+path."""
    by_pid = {p["pid"]: p for p in processes}
    return [a for a in apps if not any(a["pid"] == t["pid"] and by_pid.get(a["pid"]) == t for t in trusted)]


def read_processes():
    import subprocess

    out = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,lstart=,comm="], capture_output=True, text=True, check=True, timeout=5
    )
    rows = []
    for line in out.stdout.splitlines():
        fields = line.strip().split(None, 7)
        if len(fields) != 8:
            raise RuntimeError("Incomplete process snapshot")
        rows.append(
            {
                "pid": int(fields[0]),
                "ppid": int(fields[1]),
                "start_time": " ".join(fields[2:7]),
                "executable": fields[7],
            }
        )
    return rows


class TransientAXError(RuntimeError):
    """An app is busy or an AX element disappeared; bounded retries only."""


class PanelSnapshot(list):
    """Observed nodes, with completeness independent of positive evidence."""

    def __init__(self):
        super().__init__()
        self.retry_errors = []
        self.complete = True
        self.error = None
        self.fatal = False
        self.diagnostics = {}


class PanelSampler:
    def __init__(self, reader):
        self.reader, self.failures = reader, {}

    def read(self, app):
        identity = (app["pid"], app.get("launch_time"))
        try:
            rows = self.reader.read(app["pid"])
            self.failures.pop(identity, None)
            return rows
        except Exception as exc:
            self.failures[identity] = self.failures.get(identity, 0) + 1
            fatal = not isinstance(exc, TransientAXError) or self.failures[identity] >= 5
            partial = getattr(exc, "snapshot", None)
            if partial:
                # Deliver evidence before reporting the gap/fatal sensor error.
                # A partial clean tree never certifies a clean sample.
                partial.complete = False
                partial.error = str(exc)
                partial.fatal = fatal
                return partial
            if fatal:
                raise
            return None  # Explicit gap; not an empty, clean panel snapshot.


class AXPanels:
    def __init__(self, *, validation_allow_missing_role=False):
        import ApplicationServices as AS

        if not AS.AXIsProcessTrusted():
            raise RuntimeError("Code-entry guard requires existing AX permission")
        self.AS = AS
        self.validation_allow_missing_role = validation_allow_missing_role
        self.missing_role_count = 0
        if hasattr(AS, "AXUIElementCopyMultipleAttributeValues"):
            from CoreFoundation import CFGetTypeID

            self._cf_type_id = CFGetTypeID

    def read(self, pid, max_nodes=2500, budget_s=2.0):
        # Retry at the sensor boundary, not in the sealed audit. Both traversals
        # share one deadline, but each traversal has its own node limit.
        rows = PanelSnapshot()
        started = time.monotonic()
        deadline = started + budget_s
        rows.diagnostics = {"visited_nodes": 0, "ipc_calls": 0, "last_attribute": None}
        if getattr(self, "validation_allow_missing_role", False):
            rows._missing_role_pending = []
        for attempt in range(2):
            try:
                self._read(pid, rows, [0], max_nodes, deadline)
                self._finish_missing_role_diagnostics(rows, deadline)
                return rows
            except Exception as exc:
                if attempt or not isinstance(exc, TransientAXError):
                    self._finish_missing_role_diagnostics(rows, deadline)
                    rows.diagnostics["elapsed_s"] = time.monotonic() - started
                    exc.snapshot = rows
                    raise
                rows.retry_errors.append(str(exc))
                time.sleep(0.05)

    def _read(self, pid, rows, count, max_nodes, deadline):
        AS = self.AS

        def budget():
            if time.monotonic() >= deadline:
                raise RuntimeError("Code-entry AX traversal truncated: time budget")

        budget()
        root = AS.AXUIElementCreateApplication(pid)
        for flag in ("AXManualAccessibility", "AXEnhancedUserInterface"):
            AS.AXUIElementSetAttributeValue(root, flag, True)
        AS.AXUIElementSetMessagingTimeout(root, 0.5)  # IPC timeout only; no UI mutation

        def attr(node, name):
            budget()
            rows.diagnostics["ipc_calls"] += 1
            rows.diagnostics["last_attribute"] = name
            err, value = AS.AXUIElementCopyAttributeValue(node, name, None)
            budget()
            if err in (-25204, -25202):
                raise TransientAXError("Code-entry AX read transient: " + str(err))
            if err not in (0, -25205, -25212):
                raise RuntimeError("Code-entry AX read incomplete: " + str(err))
            return value if err == 0 else None

        def attributes(node):
            # One IPC per node, with stop-on-error disabled so a later failed
            # attribute cannot erase an already observed forbidden title.
            names = ("AXRole", "AXTitle", "AXIdentifier", "AXChildren")
            if not hasattr(AS, "AXUIElementCopyMultipleAttributeValues"):
                return lambda name: attr(node, name)
            budget()
            rows.diagnostics["ipc_calls"] += 1
            rows.diagnostics["last_attribute"] = ",".join(names)
            err, values = AS.AXUIElementCopyMultipleAttributeValues(node, list(names), 0, None)
            budget()
            if err in (-25204, -25202):
                raise TransientAXError("Code-entry AX read transient: " + str(err))
            if err != 0 or values is None or len(values) != len(names):
                raise RuntimeError("Code-entry AX batch incomplete: " + str(err))

            def value(name):
                raw = values[names.index(name)]
                if (
                    raw is not None
                    and self._cf_type_id(raw) == AS.AXValueGetTypeID()
                    and AS.AXValueGetType(raw) == AS.kAXValueAXErrorType
                ):
                    ok, code = AS.AXValueGetValue(raw, AS.kAXValueAXErrorType, None)
                    if not ok:
                        raise RuntimeError("Code-entry AX batch error unreadable")
                    if code in (-25204, -25202):
                        raise TransientAXError("Code-entry AX read transient: " + str(code))
                    if code in (-25205, -25212):
                        return None
                    raise RuntimeError("Code-entry AX read incomplete: " + str(code))
                return raw

            return value

        tolerant = getattr(self, "validation_allow_missing_role", False)
        stack = list(attr(root, "AXWindows") or [])
        if tolerant:
            stack = [(node, ()) for node in stack]
        root_count = len(stack)
        visited = 0
        while stack:
            if count[0] >= max_nodes:
                raise RuntimeError("Code-entry AX traversal truncated")
            budget()
            node = stack.pop()
            count[0] += 1
            visited += 1
            if tolerant:
                node, parents = node
            rows.diagnostics["visited_nodes"] += 1
            get = attributes(node)
            role = str(get("AXRole") or "")
            if not role:
                if not tolerant:
                    raise RuntimeError("Code-entry AX role unavailable")
                self.missing_role_count = getattr(self, "missing_role_count", 0) + 1
                rows.diagnostics["missing_role_count"] = self.missing_role_count
                rows.diagnostics["missing_role_count_sample"] = (
                    rows.diagnostics.get("missing_role_count_sample", 0) + 1
                )
                if len(rows._missing_role_pending) < 8:
                    rows._missing_role_pending.append((node, parents))
            if role in PANEL_ROLES:
                row = {"role": role}
                rows.append(row)
                # Preserve a matching title even if the next attribute fails.
                row["title"] = str(get("AXTitle") or "")
                row["identifier"] = str(get("AXIdentifier") or "")
            # No menu bar: dormant menu items are not open code-entry panels.
            children = list(get("AXChildren") or [])
            stack.extend([(child, parents + (node,)) for child in children] if tolerant else children)
        if root_count and visited <= root_count:
            raise TransientAXError("Code-entry AX contains only window shells")

    def _finish_missing_role_diagnostics(self, rows, deadline):
        pending = getattr(rows, "_missing_role_pending", [])
        if pending:
            # Extra metadata must never consume a child's traversal budget.
            rows.diagnostics["missing_role_nodes"] = [
                self._missing_role_diagnostic(node, parents, deadline) for node, parents in pending
            ]
            pending.clear()

    def _missing_role_diagnostic(self, node, parents, deadline):
        """Best-effort metadata only: never read AXValue or document content.

        Extra IPC is restricted to validation and the existing traversal deadline.
        AX errors here describe diagnostic gaps; traversal/retry semantics remain
        governed by the actual role/children reads above.
        """
        AS = self.AS

        def describe(element):
            row = {}
            for field, name in (("role", "AXRole"), ("subrole", "AXSubrole"), ("title", "AXTitle")):
                if time.monotonic() >= deadline:
                    row[field] = None
                    row["diagnostic_truncated"] = True
                    continue
                try:
                    err, value = AS.AXUIElementCopyAttributeValue(element, name, None)
                    row[field] = str(value or "")[:240] if err == 0 else None
                    if err:
                        row[field + "_error"] = err
                except Exception as exc:
                    row[field] = None
                    row[field + "_error"] = type(exc).__name__
            return row

        # Root window plus nearest ancestors, bounded even on malformed deep trees.
        selected = parents if len(parents) <= 16 else parents[:1] + parents[-15:]
        chain = [describe(parent) for parent in selected]
        result = {
            "node": describe(node),
            "parent_chain": chain,
            "parent_chain_truncated": len(selected) != len(parents),
            "window_title": chain[0].get("title") if chain else None,
            "attribute_names": [],
        }
        if time.monotonic() < deadline:
            try:
                err, names = AS.AXUIElementCopyAttributeNames(node, None)
                result["attribute_names"] = [str(name) for name in (names or [])][:128] if err == 0 else []
                if err:
                    result["attribute_names_error"] = err
            except Exception as exc:
                result["attribute_names_error"] = type(exc).__name__
        else:
            result["attribute_names_error"] = "diagnostic time budget"
        if not chain:
            result["window_title"] = result["node"].get("title")
        return result
