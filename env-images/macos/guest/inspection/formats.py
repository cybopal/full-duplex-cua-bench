"""Read and normalize exported vCards."""

import re

VOLATILE = {"DTSTAMP", "LAST-MODIFIED", "CREATED", "PRODID", "REV", "SEQUENCE"}


def split_quoted(s, separator):
    parts = []
    start = 0
    quoted = False
    escaped = False
    for i, c in enumerate(s):
        if escaped:
            escaped = False
            continue
        if c == "\\":
            escaped = True
            continue
        if c == '"':
            quoted = not quoted
        if c == separator and (not quoted):
            parts.append(s[start:i])
            start = i + 1
    if quoted:
        raise ValueError("Unclosed quoted parameter")
    return parts + [s[start:]]


def unescape(s):
    return re.sub("\\\\([nN,;\\\\])", lambda m: "\n" if m[1].lower() == "n" else m[1], s)


def parse(raw, kind):
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    if "\x00" in text:
        raise ValueError("NUL in text export")
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")):
            if not lines:
                raise ValueError("Fold without content line")
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    roots = []
    stack = []
    for line in lines:
        pieces = split_quoted(line, ":")
        if len(pieces) < 2:
            raise ValueError("Malformed content line")
        head = split_quoted(pieces[0], ";")
        value = ":".join(pieces[1:])
        name = head[0].upper()
        params = []
        for part in head[1:]:
            if "=" not in part:
                raise ValueError("Parameter without equals")
            k, v = part.split("=", 1)
            params.append((k.upper(), v.strip('"')))
        if name == "BEGIN":
            node = {"kind": value.upper(), "properties": [], "children": []}
            if stack:
                stack[-1]["children"].append(node)
            else:
                roots.append(node)
            stack.append(node)
        elif name == "END":
            if not stack or stack[-1]["kind"] != value.upper():
                raise ValueError("Unbalanced component")
            stack.pop()
        else:
            if not stack:
                raise ValueError("Property outside component")
            stack[-1]["properties"].append([name, sorted(params), value])
    if stack or not roots or any((n["kind"] != kind for n in roots)):
        raise ValueError("Missing/wrong component")
    return roots


def props(node, name):
    return [p for p in node["properties"] if p[0] == name]


def one(node, name, default=None):
    ps = props(node, name)
    if len(ps) > 1:
        raise ValueError("Duplicate " + name)
    return ps[0][2] if ps else default


def canonical(node, omit=()):
    import json

    return {
        "kind": node["kind"],
        "properties": sorted(
            [p for p in node["properties"] if p[0] not in VOLATILE | set(omit)],
            key=lambda x: json.dumps(x, ensure_ascii=False),
        ),
        "children": sorted(
            [canonical(c, omit) for c in node["children"]],
            key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False),
        ),
    }
