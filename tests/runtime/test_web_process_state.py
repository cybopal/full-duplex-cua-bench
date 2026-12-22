"""No module of the Web environment keeps state that a trial could inherit from an earlier one.

All trials of a run share one process, so a value a module keeps between calls is shared by every trial after
it. This test reads the source of ``duplexcua/envs/web`` and lists everything that can hold such a value:

``cache``      a function memoised by a decorator
``global``     a module variable a function rebinds
``object``     a module or class variable bound to the result of a call that is not known to be a constant
``container``  a module or class variable bound to an empty container
``mutated``    a module or class variable bound to a container that a function changes
``default``    a mutable default argument
``attribute``  an attribute set on a module, class or function from inside a function

Each one must be listed in ``RESET_SAFE`` with the reason why resetting an application cannot make it wrong.
State of a trial is not listed here: it is declared with ``trial_state.per_trial`` and goes with the trial.
"""
import ast
from pathlib import Path

import pytest

import duplexcua.envs.web as web

ROOT = Path(web.__file__).parent

# Calls whose result is a constant of the process: configuration, compiled patterns, immutable records.
CONSTANT_CALLS = {
    # configuration read when the module is imported; `suite.activate` refuses a second deployment in a process
    "os.environ.get", "app_url", "app_port", "service_url", "service_host", "data_dir", "os.path.join", "int", "float",
    # immutable values
    "re.compile", "frozenset", "tuple", "ord", "ZoneInfo", "datetime.datetime", "TypeVar", "field",
    "ToolSpec", "PlatformProfile", "WebSettings", "Profile", "TokenIssue", "ResetPlan", "_ready", "_sh",
    # a module __getattr__ that resolves the manifest path on every access
    "seed.manifest_path_attribute",
    # the declaration of a per-trial value: holds the factory, never a value
    "per_trial",
}
NONEMPTY_CONSTANT_CALLS = {"set"}  # set("...") spells out a constant set; set() is an empty container
MUTATORS = {"add", "append", "appendleft", "clear", "discard", "extend", "insert", "pop", "popitem", "remove",
            "setdefault", "update", "sort", "reverse"}

PAGE_RULES = ("the page rules of an application, built once from the dataset and the ids of the seed manifest; "
              "both belong to the deployment, and a reset restores the application to exactly that seed")
MANIFEST = ("ids of the seed manifest, which belongs to the image build of the deployment; a reset restores the "
            "application to that seed and a process serves one deployment")
RESET_SAFE = {
    **{f"apps/{app}.py:object:DOM_PREDICATES": PAGE_RULES
       for app in ("answer", "dining", "finance", "gitea", "mail", "mastodon", "mattermost", "navidrome", "news",
                   "nextcloud", "openwebui", "peertube", "shop", "travel")},
    "apps/answer.py:cache:_question_ids": MANIFEST,
    "apps/mastodon.py:cache:_dm_thread_ids": MANIFEST,
    "apps/mastodon.py:cache:_digest_sql": MANIFEST + "; the statement holds the test user's account id only",
    "apps/peertube.py:cache:_video_ids": MANIFEST,
    "data.py:cache:_load": "parsed files of the dataset directory, which no trial and no reset writes",
    "dom_state.py:object:_inflight": "weak map from a browser page to its running evaluation; pages end with "
                                     "the browser of their trial",
    "trial_state.py:container:_open": "the table of open trial states itself; the environment replaces an "
                                      "application's entry after every reset and removes it when it closes",
    "trial_state.py:object:_open_lock": "the lock of that table",
}


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def is_container(node):
    return isinstance(node, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp))


def is_empty_container(node):
    if isinstance(node, (ast.Dict, ast.List, ast.Set)):
        return not (node.keys if isinstance(node, ast.Dict) else node.elts)
    return (isinstance(node, ast.Call) and dotted(node.func) in ("dict", "list", "set", "defaultdict", "Counter",
                                                                   "collections.defaultdict", "collections.Counter",
                                                                   "collections.OrderedDict", "collections.deque")
            and not node.args and not node.keywords)


def functions(tree):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))]


def changed_names(tree):
    """Names a function changes in place: ``name[...] = ``, ``del name[...]``, ``name += ``, ``name.add(...)``."""
    names = set()
    for function in functions(tree):
        for node in ast.walk(function):
            targets = []
            if isinstance(node, (ast.Assign, ast.Delete)):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for target in targets:
                if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
                    names.add(target.value.id)
                elif isinstance(target, ast.Name) and isinstance(node, ast.AugAssign):
                    names.add(target.id)
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATORS
                    and isinstance(node.func.value, ast.Name)):
                names.add(node.func.value.id)
    return names


def bindings(body):
    """(name, value) of the simple assignments of a module or class body."""
    for node in body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield target.id, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
            yield node.target.id, node.value


def process_state(source):
    """``kind:name`` of everything in a module that can carry a value from one call to a later one."""
    tree = ast.parse(source)
    found = set()
    changed = changed_names(tree)
    owners = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            owners.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    scopes = [("", tree.body)] + [(node.name + ".", node.body) for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    for prefix, body in scopes:
        for name, value in bindings(body):
            if is_empty_container(value):
                found.add(f"container:{prefix}{name}")
            elif is_container(value):
                if name in changed:
                    found.add(f"mutated:{prefix}{name}")
            elif isinstance(value, ast.Call):
                callee = dotted(value.func)
                constant = callee in CONSTANT_CALLS or (callee in NONEMPTY_CONSTANT_CALLS and value.args)
                if not constant:
                    found.add(f"object:{prefix}{name}")
    for function in functions(tree):
        name = getattr(function, "name", "<lambda>")
        for decorator in getattr(function, "decorator_list", ()):
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if "cache" in (dotted(target) or ""):
                found.add(f"cache:{name}")
        for default in (*function.args.defaults, *function.args.kw_defaults):
            if default is not None and (is_container(default) or is_empty_container(default)):
                found.add(f"default:{name}")
        for node in ast.walk(function):
            if isinstance(node, ast.Global):
                found.update(f"global:{n}" for n in node.names)
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) \
                        and target.value.id in owners:
                    found.add(f"attribute:{target.value.id}.{target.attr}")
    return found


def scan():
    found = {}
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        for entry in process_state(path.read_text(encoding="utf-8")):
            found[f"{relative}:{entry}"] = path
    return found


def test_only_registered_state_outlives_a_trial():
    found = scan()
    unregistered = sorted(set(found) - set(RESET_SAFE))
    assert not unregistered, (
        "state that would be shared by every trial of a process:\n  " + "\n  ".join(unregistered)
        + "\nKeep it per trial (duplexcua.envs.web.trial_state.per_trial), or, when a reset of the application "
          "cannot invalidate it, add it to RESET_SAFE with the reason.")


def test_the_register_lists_nothing_that_is_gone():
    assert sorted(set(RESET_SAFE) - set(scan())) == []


def test_application_modules_hold_no_client_or_pool():
    """What the application modules need across calls is declared per trial; the register has none of it."""
    for key in RESET_SAFE:
        if key.startswith("apps/"):
            kind = key.split(":")[1]
            assert kind == "cache" or key.endswith(":DOM_PREDICATES"), key


@pytest.mark.parametrize("source, expected", [
    ("import functools\n@functools.lru_cache(maxsize=None)\ndef f():\n    return 1\n", {"cache:f"}),
    ("from functools import cache\n@cache\ndef f():\n    return 1\n", {"cache:f"}),
    ("_token = None\ndef f():\n    global _token\n    _token = 1\n", {"global:_token"}),
    ("_api = Client(base_url=URL)\n", {"object:_api"}),
    ("_pool = ThreadPoolExecutor(4)\n", {"object:_pool"}),
    ("_seen = {}\n", {"container:_seen"}),
    ("_seen: dict = dict()\n", {"container:_seen"}),
    ("_seen = set()\n", {"container:_seen"}),
    ("NAMES = {'a': 1}\ndef f(k):\n    NAMES[k] = 2\n", {"mutated:NAMES"}),
    ("ROWS = [1]\ndef f():\n    ROWS.append(2)\n", {"mutated:ROWS"}),
    ("def f(seen=[]):\n    return seen\n", {"default:f"}),
    ("def f():\n    f.token = 1\n", {"attribute:f.token"}),
    ("import os\ndef f():\n    os.cached = 1\n", {"attribute:os.cached"}),
    ("class C:\n    sessions = {}\n", {"container:C.sessions"}),
    # constants and per-trial declarations are not state
    ("import re\nPORT = int('1')\nP = re.compile('x')\nNAMES = {'a': 1}\nT = ('a',)\nS = set('ab')\n"
     "_api = per_trial('notes', lambda: Client())\ndef f(k, names=None):\n    local = {}\n    local[k] = NAMES[k]\n",
     set()),
])
def test_the_scan_sees(source, expected):
    assert process_state(source) == expected
