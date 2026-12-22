"""Web environment data from the dataset directory (``$DUPLEXCUA_DATA/env/web/``).

Facts about the seeded applications that conditions and checks refer to (names of seeded objects, seed
boundaries, page conditions that quote seeded text) are data, not code. They are read here, by path relative to
``env/web/``, and never by a path relative to a source file.

  apps/<app>.json     page conditions and seed facts used by ``duplexcua.envs.web.apps.<app>``
  checks/<app>.json   seed facts used by ``duplexcua.envs.web.checks.<app>``
  check_tiers.json    how each text comparison of a check is made
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from duplexcua.tasks import DATA_ENV, DatasetError, data_root

ENV_DIR = "env/web"


@lru_cache(maxsize=None)
def _load(path: str) -> Any:
    return json.loads(Path(path).read_bytes())


def env_data(relative: str) -> Any:
    """Parsed JSON of ``env/web/<relative>`` in the dataset directory."""
    path = data_root() / ENV_DIR / relative
    if not path.is_file():
        raise DatasetError(f"environment data not found: {path} (set ${DATA_ENV} to the dataset directory)")
    return _load(str(path))


def app_data(app: str) -> Mapping[str, Any]:
    """Page conditions and seed facts of one application."""
    return env_data(f"apps/{app}.json")


def check_data(app: str) -> Mapping[str, Any]:
    """Seed facts the final-state checks of one application use."""
    return env_data(f"checks/{app}.json")
