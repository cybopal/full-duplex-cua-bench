"""Facts about the disk image volume of the Finder tasks, under the names card predicates use."""
from __future__ import annotations

import copy
from typing import Any, Mapping


def with_volume_facts(state: Mapping[str, Any], volume: Mapping[str, Any]) -> dict:
    """A copy of the state with ``volume_present``, ``volume_attached`` and ``volume_files``.

    ``volume`` is ``{"name", "image_suffixes"}`` from the dataset. The volume's files are known only while it
    is mounted; an audit of the image made after it was ejected is not evidence about the live volume.
    """
    view = copy.deepcopy(dict(state))
    if "volumes" in view and "volume_present" not in view:
        mounted = volume["name"] in view["volumes"].get("mounted", [])
        view["volume_present"] = mounted
        view["volume_attached"] = mounted or any(
            str(image.get("image_path", "")).endswith(tuple(volume["image_suffixes"]))
            for image in view["volumes"].get("attached_images", []))
        view["volume_files"] = view.get("dmg_audit", {}).get("files") if mounted else None
    if isinstance(view.get("initial"), dict):
        view["initial"] = with_volume_facts(view["initial"], volume)
    return view
