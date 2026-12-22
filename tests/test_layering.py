"""Which package may import which: read from the source of every module, wherever the import stands."""
import ast
from pathlib import Path

import pytest

import duplexcua

ROOT = Path(duplexcua.__file__).parent
PLATFORMS = {path.name for path in (ROOT / "envs").iterdir() if (path / "__init__.py").is_file()}
# Everything but the platforms themselves and the command line, which puts the parts together.
SHARED = {path.name for path in ROOT.iterdir() if (path / "__init__.py").is_file()} - {"api", "envs", "cli"}


def imported(source, package):
    """The names (modules, or members of modules) that ``source``, a module of ``package``, imports."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package.split(".")[:len(package.split(".")) - node.level + 1] if node.level else []
            base = ".".join(base + ([node.module] if node.module else []))
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def imports_of(directory):
    """``(module file, imported name)`` for every module below a directory of the package."""
    for path in sorted((ROOT / directory).rglob("*.py")):
        package = ".".join(("duplexcua", *path.parent.relative_to(ROOT).parts))
        for name in sorted(imported(path.read_text(encoding="utf-8"), package)):
            yield path.relative_to(ROOT).as_posix(), name


def inside(name, package):
    return name == package or name.startswith(package + ".")


def test_the_contracts_import_nothing_from_the_package():
    found = [(module, name) for module, name in imports_of("api")
             if inside(name, "duplexcua") and not inside(name, "duplexcua.api")]
    assert found == []


@pytest.mark.parametrize("platform", sorted(PLATFORMS))
def test_a_platform_does_not_import_another(platform):
    others = PLATFORMS - {platform}
    found = [(module, name) for module, name in imports_of(f"envs/{platform}")
             if any(inside(name, f"duplexcua.envs.{other}") for other in others)]
    assert found == []


@pytest.mark.parametrize("package", sorted(SHARED))
def test_shared_packages_do_not_import_a_platform(package):
    assert [(module, name) for module, name in imports_of(package) if inside(name, "duplexcua.envs")] == []


@pytest.mark.parametrize("source, package, expected", [
    ("from ..agents.base import BaseSession", "duplexcua.api", "duplexcua.agents.base"),
    ("def f():\n    from . import agent", "duplexcua.api", "duplexcua.api.agent"),
    ("import duplexcua.runner.link", "duplexcua.api", "duplexcua.runner.link"),
    ("from duplexcua.envs import web", "duplexcua.runner", "duplexcua.envs.web")])
def test_every_form_of_import_is_seen(source, package, expected):
    assert expected in imported(source, package)


@pytest.mark.parametrize("package", ["audio", "runner", "simulator", "matching", "agents", "trace", "tasks"])
def test_runtime_does_not_load_platform_scoring(package):
    # The shared configuration loader may use the judge configuration.
    found = [(module, name) for module, name in imports_of(package)
             if name.startswith("duplexcua.scoring.") and not inside(name, "duplexcua.scoring.judge")]
    assert found == []
