"""Manifest-backed clip references on the host and verified waveforms in the engine."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import wave

import numpy as np

from duplexcua.audio.clips import SAMPLE_RATE, ClipPiece, UserClip


class ManifestClips:
    @classmethod
    def from_dataset(cls, root, source, item_id):
        if source not in ("human", "synthetic"):
            raise ValueError("invalid macOS voice source")
        root = Path(root)
        manifests = root / "manifests/macos"
        records = json.loads((manifests / "clips.json").read_bytes())[source][item_id]
        bounds = {}
        if source == "human":
            index = json.loads((manifests / "speech_bounds.json").read_bytes())
            bounds = {r["sha256"]: index[r["sha256"]] for r in records.values() if r["sha256"] in index}
        return cls(root / "audio/macos" / source, records, bounds)

    def __init__(self, directory, records, bounds):
        self.directory = Path(directory)
        self.records, self.bounds = records, bounds
        self.by_name = {}
        for record in records.values():
            name = self._name(record)
            if name in self.by_name and self.by_name[name]["sha256"] != record["sha256"]:
                raise ValueError("conflicting audio records")
            self.by_name[name] = record

    @staticmethod
    def _name(record):
        components = (record["voice"], record["file"])
        if any(not x or x in (".", "..") or "/" in x or "\\" in x for x in components):
            raise ValueError("invalid audio path")
        return "/".join(components)

    def describe(self):
        voices = sorted({record["voice"] for record in self.records.values()})
        return {"source": self.directory.name, "voice": voices[0] if len(voices) == 1 else voices}

    def reference(self, field, utt_id, *, background=False):
        record = self.records[field]
        return UserClip(utt_id, (), record["samples"] / SAMPLE_RATE, 0, background=background,
                        file=self._name(record), sha256=record["sha256"])

    def resolve(self, name):
        record = self.by_name[name]
        path = (self.directory / name).resolve()
        if not path.is_relative_to(self.directory.resolve()):
            raise ValueError("clip outside audio directory")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != record["sha256"]:
            raise ValueError("recording digest mismatch")
        with wave.open(io.BytesIO(data)) as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise ValueError("expected mono PCM16 at 16 kHz")
            raw = wav.readframes(wav.getnframes())
        if (record["sample_rate"] != SAMPLE_RATE or record["samples"] * 2 != len(raw)
                or record["pcm_sha256"] != hashlib.sha256(raw).hexdigest()):
            raise ValueError("sample manifest mismatch")
        samples = np.frombuffer(raw, "<i2").astype(np.float32)
        if digest in self.bounds:
            first, last, count = self.bounds[digest]
            if count != samples.size or not 0 <= first <= last < count:
                raise ValueError("invalid speech bounds")
            end = last + 1
        else:
            voiced = np.flatnonzero(np.abs(samples) > 100)
            first, end = (int(voiced[0]), int(voiced[-1]) + 1) if voiced.size else (0, 0)
        piece = ClipPiece(samples / 32768, first, end)
        return UserClip("", (piece,), samples.size / SAMPLE_RATE, first / SAMPLE_RATE, file=name, sha256=digest)


def bind_clips(root, source, cards):
    """Verify every selected recording before boot and pin the manifests for resume."""
    from duplexcua.runner.voices import VoiceBinding, VoiceError

    manifests = root / "manifests/macos"
    if source not in ("human", "synthetic"):
        raise VoiceError("expected human or synthetic audio")
    files = ["clips.json"] + (["speech_bounds.json"] if source == "human" else [])
    try:
        data = {f: (manifests / f).read_bytes() for f in files}
        hashes = {f: hashlib.sha256(raw).hexdigest() for f, raw in data.items()}
        records = json.loads(data["clips.json"])[source]
        bounds = json.loads(data.get("speech_bounds.json", b"{}"))
        audio = root / "audio/macos" / source
        for item_id, card in cards.items():
            clips = ManifestClips(audio, records[item_id], bounds)
            for field in ("opening", "events"):
                for index in range(len(card[field])):
                    if f"{field}[{index}]" not in clips.records:
                        raise ValueError(f"missing recording for {item_id} {field}[{index}]")
            for name in clips.by_name:
                clips.resolve(name)
    except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
        raise VoiceError(f"invalid macOS {source} recordings: {exc}") from exc
    return VoiceBinding(source, {i: audio for i in cards}, hashes)
