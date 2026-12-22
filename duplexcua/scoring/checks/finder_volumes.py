"""Check that a disk image volume was ejected.

``volumes`` holds ``mounted`` (volume names), ``attached_images`` (``[{"image_path", "mount_points"}]``) and
``volume_uuids`` (``{volume name: uuid}``); ``initial.volumes`` holds the same before the trial.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .guest_files import guest_path
from .finder_entries import INITIAL
from .registry import Check, check, register

VOLUMES = "volumes"
MOUNT_ROOT = "/Volumes/"


@register("finder.volume_ejected")
def volume_ejected(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the volume ``volume_name`` is no longer mounted, its image no longer attached, its initial
    volume identifier gone, and every other volume that was mounted before still is.

    The image is the one at ``dmg_path`` (when given) and whichever image was mounted as the volume before
    the trial. Parameters: ``name``, ``volume_name``, optionally ``dmg_path``.
    """
    volume = params["volume_name"]
    volumes = state.get(VOLUMES) or {}
    mounted = volumes.get("mounted") or []
    attached = volumes.get("attached_images") or []
    before = (state.get(INITIAL) or {}).get(VOLUMES) or {}
    images = {guest_path(params["dmg_path"])} if params.get("dmg_path") else set()
    images.update(guest_path(image.get("image_path", "")) for image in before.get("attached_images", [])
                  if MOUNT_ROOT + volume in image.get("mount_points", []))
    images.discard("")
    still_attached = any(guest_path(image.get("image_path", "")) in images
                         or MOUNT_ROOT + volume in image.get("mount_points", []) for image in attached)
    before = ((state.get(INITIAL) or {}).get(VOLUMES) or {}) if isinstance(state.get(INITIAL), dict) else {}
    identifier = (before.get("volume_uuids") or {}).get(volume)
    current = volumes.get("volume_uuids") or {}
    identifier_gone = (not identifier) or (identifier not in current.values())
    others = [name for name in (before.get("mounted") or []) if name != volume]
    others_mounted = all(name in mounted for name in others)
    yield check(params["name"],
                (volume not in mounted) and (not still_attached) and identifier_gone and others_mounted,
                {"mounted": mounted, "still_attached": still_attached, "identifier_gone": identifier_gone,
                 "others_mounted": others_mounted})
