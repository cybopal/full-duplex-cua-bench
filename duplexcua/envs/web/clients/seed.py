"""Files that describe the seeded state of an application image.

A seed manifest lists the identifiers the image build generated (object ids, tokens of read-only accounts). It
belongs to one image build, so a deployment may supply its own under ``$DUPLEXCUA_WEB_SEED_DIR/<app>/``; otherwise
the manifest of the dataset (``env/web/seed/<app>/seed_manifest.json``) is used. Nothing is read at import time.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from duplexcua.envs.web.data import ENV_DIR, env_data
from duplexcua.tasks import DatasetError, data_root

SEED_DIR_ENV = "DUPLEXCUA_WEB_SEED_DIR"
MANIFEST_NAME = "seed_manifest.json"


def deployment_file(app: str, name: str) -> Path | None:
    """``$DUPLEXCUA_WEB_SEED_DIR/<app>/<name>`` if the deployment supplies that file, else None."""
    root = os.environ.get(SEED_DIR_ENV)
    path = Path(root) / app / name if root else None
    return path if path is not None and path.is_file() else None


def manifest_path(app: str) -> str:
    """Path of the seed manifest in use: the deployment's file if there is one, else the dataset's.

    The dataset path is returned whether or not the file exists.
    """
    return str(deployment_file(app, MANIFEST_NAME) or data_root() / ENV_DIR / "seed" / app / MANIFEST_NAME)


def load_manifest(app: str) -> Any:
    """The parsed seed manifest of an application.

    Raises FileNotFoundError when neither the deployment nor the dataset has one.
    """
    supplied = deployment_file(app, MANIFEST_NAME)
    if supplied is not None:
        return json.loads(supplied.read_bytes())
    try:
        return env_data(f"seed/{app}/{MANIFEST_NAME}")
    except DatasetError as error:
        raise FileNotFoundError(str(error)) from None


def manifest_path_attribute(app: str):
    """A module ``__getattr__`` that provides ``MANIFEST_PATH`` (:func:`manifest_path`), resolved on each access."""
    def __getattr__(name: str) -> str:
        if name == "MANIFEST_PATH":
            return manifest_path(app)
        raise AttributeError(name)
    return __getattr__
