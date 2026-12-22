"""A parser for Sieve mail filter scripts (RFC 5228) and tests on the rules it finds.

:func:`parse_sieve` turns a script into a tree of :class:`SieveNode` commands; :func:`sieve_actions` lists every
action with the conditions it stands under. The remaining functions answer questions about those conditions: is
the rule disabled, does it select a sender, which date range does it cover.
"""
from __future__ import annotations

import datetime
import re

_TOKEN = re.compile(r"""
    (?P<ws>\s+) | (?P<hash>\#[^\n]*) | (?P<bracket>/\*.*?\*/) |
    (?P<text>text:[ \t]*(?:\#[^\n]*)?\r?\n(?P<body>.*?)\r?\n\.\r?\n) |
    (?P<str>"(?:[^"\\]|\\.)*") | (?P<num>\d+[KMGkmg]?) | (?P<tag>:[A-Za-z_][\w-]*) |
    (?P<ident>[A-Za-z_][\w.-]*) | (?P<punct>[\[\](){},;])
""", re.S | re.X)


def _tokens(script):
    pos, out = 0, []
    while pos < len(script):
        m = _TOKEN.match(script, pos)
        if not m:
            raise ValueError(f"sieve syntax error near {script[pos:pos + 30]!r}")
        pos = m.end()
        if m.group("ws") or m.group("hash") or m.group("bracket"):
            continue
        if m.group("text") is not None:
            lines = m.group("body").split("\n")
            value = "\n".join(l[1:] if l.startswith("..") else l for l in lines).replace("\r", "")
            out.append(("str", value))
        elif m.group("str") is not None:
            out.append(("str", re.sub(r"\\(.)", r"\1", m.group("str")[1:-1])))
        elif m.group("num") is not None:
            out.append(("num", m.group("num")))
        elif m.group("tag") is not None:
            out.append(("tag", m.group("tag").lower()))
        elif m.group("ident") is not None:
            out.append(("ident", m.group("ident").lower()))
        else:
            out.append(("punct", m.group("punct")))
    return out


SIEVE_TAGS_WITH_VALUE = {":comparator", ":zone", ":value", ":count", ":index", ":days", ":seconds",
                         ":subject", ":from", ":addresses", ":handle", ":flags", ":importance",
                         ":message", ":options", ":specialuse"}


class SieveNode:
    def __init__(self, name, args, tests, block=None):
        self.name, self.args, self.tests, self.block = name, args, tests, block

    def tagged(self, tag):
        """Value of a value-taking ``tag``, True for a bare tag, None if absent."""
        for i, (kind, val) in enumerate(self.args):
            if kind == "tag" and val == tag:
                if tag in SIEVE_TAGS_WITH_VALUE and i + 1 < len(self.args):
                    return self.args[i + 1][1]
                return True
        return None

    def positional(self):
        """Arguments that are not tags or tag values."""
        out, skip = [], False
        for kind, val in self.args:
            if skip:
                skip = False
                continue
            if kind == "tag":
                skip = val in SIEVE_TAGS_WITH_VALUE
                continue
            out.append(val)
        return out


class _SieveParser:
    def __init__(self, tokens):
        self.t, self.i = tokens, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, kind=None, value=None):
        tok = self.peek()
        if tok[0] is None or (kind and tok[0] != kind) or (value and tok[1] != value):
            raise ValueError(f"sieve parse error at token {self.i}: {tok}")
        self.i += 1
        return tok

    def commands(self, until=None):
        out = []
        while self.peek()[0] is not None and self.peek() != ("punct", until):
            out.append(self.command())
        return out

    def arguments(self):
        args = []
        while True:
            kind, val = self.peek()
            if kind in ("str", "num", "tag"):
                self.i += 1
                args.append((kind, val))
            elif (kind, val) == ("punct", "["):
                self.i += 1
                items = []
                while self.peek() != ("punct", "]"):
                    items.append(self.take("str")[1])
                    if self.peek() == ("punct", ","):
                        self.i += 1
                self.take("punct", "]")
                args.append(("list", items))
            else:
                return args

    def test(self):
        name = self.take("ident")[1]
        args = self.arguments()
        tests = []
        if self.peek() == ("punct", "("):
            self.i += 1
            tests.append(self.test())
            while self.peek() == ("punct", ","):
                self.i += 1
                tests.append(self.test())
            self.take("punct", ")")
        elif self.peek()[0] == "ident":
            tests.append(self.test())
        return SieveNode(name, args, tests)

    def command(self):
        name = self.take("ident")[1]
        args = self.arguments()
        tests = []
        if self.peek()[0] == "ident":
            tests.append(self.test())
        elif self.peek() == ("punct", "("):
            self.i += 1
            tests.append(self.test())
            while self.peek() == ("punct", ","):
                self.i += 1
                tests.append(self.test())
            self.take("punct", ")")
        block = None
        if self.peek() == ("punct", "{"):
            self.i += 1
            block = self.commands(until="}")
            self.take("punct", "}")
        else:
            self.take("punct", ";")
        return SieveNode(name, args, tests, block)


def parse_sieve(script):
    return _SieveParser(_tokens(script)).commands()


def sieve_actions(commands, conds=()):
    """Yield (action_node, conditions, sibling_actions) for every action."""
    for cmd in commands:
        if cmd.name in ("if", "elsif", "else"):
            extra = cmd.tests if cmd.name != "else" else [SieveNode("else", [], [])]
            yield from sieve_actions(cmd.block or [], tuple(conds) + tuple(extra))
        elif cmd.block is None:
            yield cmd, list(conds), [c for c in commands if c.block is None]


def conjuncts(conds):
    """Flatten nested allof (and single-child anyof) into a list of tests."""
    out = []
    for t in conds:
        if t.name == "allof" or (t.name == "anyof" and len(t.tests) == 1):
            out.extend(conjuncts(t.tests))
        else:
            out.append(t)
    return out


def as_list(v):
    """``v`` itself when it is a list, else ``[v]`` (a Sieve argument is one string or a string list)."""
    return v if isinstance(v, list) else [v]


def is_disabled(conds):
    for t in conjuncts(conds):
        if t.name == "false":
            return True
        if t.name == "not" and t.tests and t.tests[0].name == "true":
            return True
    return False


def sender_test_matches(test, sender):
    """True if ``test`` is a positive From test selecting ``sender``."""
    if test.name not in ("header", "address", "envelope"):
        return False
    pos = test.positional()
    if len(pos) < 2:
        return False
    headers = [h.lower() for h in as_list(pos[0])]
    if test.name == "envelope":
        if "from" not in headers:
            return False
    elif "from" not in headers:
        return False
    local = sender.split("@")[0]
    is_match = test.tagged(":is") or not any(test.tagged(t) for t in (":contains", ":matches", ":regex"))
    for key in as_list(pos[1]):
        key = key.lower()
        if is_match and key == sender:
            return True
        if test.tagged(":contains") and key in sender and local in key:
            return True
        if test.tagged(":matches") and re.fullmatch(re.escape(key).replace(r"\*", ".*").replace(r"\?", "."), sender) \
                and local in key:
            return True
    return False


def date_bounds(conds):
    """(first, last) day from currentdate/date relational tests: "gt d" starts on d + 1, "lt d" ends on d - 1."""
    lower = upper = None
    for t in conjuncts(conds):
        if t.name not in ("currentdate", "date"):
            continue
        rel = t.tagged(":value")
        pos = t.positional()
        if t.name == "date":
            pos = pos[1:]
        if not isinstance(rel, str) or len(pos) < 2 or pos[0] not in ("date", "iso8601"):
            continue
        for key in as_list(pos[1]):
            try:
                d = datetime.date.fromisoformat(key[:10])
            except ValueError:
                continue
            one = datetime.timedelta(days=1)
            if rel in ("ge", "gt"):
                d = d + one if rel == "gt" else d
                lower = d if lower is None else max(lower, d)
            elif rel in ("le", "lt"):
                d = d - one if rel == "lt" else d
                upper = d if upper is None else min(upper, d)
    return lower, upper
