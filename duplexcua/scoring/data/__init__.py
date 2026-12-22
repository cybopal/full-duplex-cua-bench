"""Generic scoring content that ships with the package: judge prompts and phrase lists.

These files hold no item content. The judge prompts are part of the hashed judge requests, so
their bytes must not change between releases that are meant to give comparable judge logs.

  <suite>/judge_prompts.json   prompts of the judge requests
  <suite>/lexicon.json         phrase lists and patterns used to classify what the user simulator said
"""
from __future__ import annotations

import json
from importlib import resources
from typing import Any


def table(suite: str, name: str) -> Any:
    """Parsed content of ``<suite>/<name>.json``."""
    return json.loads(resources.files(__name__).joinpath(suite, f"{name}.json").read_bytes())
