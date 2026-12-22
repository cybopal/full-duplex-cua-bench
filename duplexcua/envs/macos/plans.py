"""Read the host's versioned setup manifest and verify all guest file inputs."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from duplexcua.api import SuiteUnavailable

SCHEMA = "macos-setup-v1"


def _read(root: Path, name: str) -> bytes:
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"missing or redirected setup file {name}")
    return path.read_bytes()


def load_plans(dataset: Path) -> dict[str, dict[str, Any]]:
    """Resolve content-addressed files before any VM starts. Keep host checks out of the setup RPC."""
    root = dataset.resolve() / "env/macos"
    try:
        manifest = json.loads(_read(root, "plans.json"))
        if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
            raise ValueError("unsupported setup manifest version")
        plans = manifest["plans"]
        if not isinstance(plans, dict) or not plans:
            raise ValueError("empty setup manifest")
        cache: dict[str, str] = {}
        for name, plan in plans.items():
            if (not isinstance(plan, dict) or not isinstance(plan["app"], str)
                    or not isinstance(plan["setup"], list) or not isinstance(plan["collect"], dict)
                    or not isinstance(plan["initial_checks"], list)):
                raise ValueError(f"invalid setup plan {name}")
            for step in plan["setup"]:
                if not isinstance(step, dict) or not isinstance(step["type"], str):
                    raise ValueError(f"invalid step in {name}")
                if step["type"] != "file":
                    continue
                digest = step["sha256"]
                if (not re.fullmatch("[0-9a-f]{64}", digest) or step.get("fixture") != f"files/{digest}"
                        or set(step) != {"type", "path", "sha256", "fixture"}):
                    raise ValueError(f"invalid file reference in {name}")
                relative = step.pop("fixture")
                if digest not in cache:
                    data = _read(root, relative)
                    if hashlib.sha256(data).hexdigest() != digest:
                        raise ValueError(f"fixture digest mismatch in {name}")
                    cache[digest] = base64.b64encode(data).decode("ascii")
                step["data"] = cache[digest]
        return plans
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise SuiteUnavailable(f"invalid env/macos setup dataset: {exc}") from exc
