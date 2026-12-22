"""Clip libraries: the recorded or synthesised lines of the simulated user.

A library is one directory of 16 kHz mono PCM16 WAV files, one per line, named by the SHA-1 of the line's text:
``<sha1>.wav`` for a line of the user, ``<sha1>.aside.wav`` for a line spoken aside, ``<sha1>.bg_<source>.wav``
for background speech of another source. A library of human recordings carries ``manifest.json`` with
``"source": "human"`` and a ``manifest.jsonl`` whose rows give each take's voice span (``voice_onset_s``,
``voice_offset_s``); a synthesised clip's voice onset is found from its signal (:func:`leading_silence`).
"""
from __future__ import annotations

import hashlib
import json
import os
import wave
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

SAMPLE_RATE = 16000
ONSET_FRAME, ONSET_HOP = 320, 160  # 20 ms frames, 10 ms hop
ONSET_FLOOR_PERCENTILE = 20
ONSET_ABOVE_FLOOR_DB, ONSET_REL_PEAK_DB, ONSET_RUN = 12.0, -26.0, 3
ONSET_RULE = {"frame_s": ONSET_FRAME / SAMPLE_RATE, "hop_s": ONSET_HOP / SAMPLE_RATE,
              "floor_percentile": ONSET_FLOOR_PERCENTILE, "above_floor_db": ONSET_ABOVE_FLOOR_DB,
              "rel_peak_db": ONSET_REL_PEAK_DB, "run_frames": ONSET_RUN}
ASIDE_EVENT_TYPES = frozenset({"distractor"})  # lines rendered as an aside
BACKGROUND_REL_DB = -10.0  # background speech RMS relative to the RMS of the trial's opening speech


def read_wav(path: str) -> np.ndarray:
    """Samples of a 16 kHz mono PCM16 WAV file as float32 in [-1, 1)."""
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError(f"{path}: expected {SAMPLE_RATE} Hz mono PCM16")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def pcm16(samples: np.ndarray) -> bytes:
    """Float samples as little-endian PCM16 bytes, clipped to [-1, 1]."""
    return (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def leading_silence(samples: np.ndarray) -> float:
    """Seconds before the voice starts: the first ``ONSET_RUN`` frames in a row whose RMS is
    ``ONSET_ABOVE_FLOOR_DB`` above the clip's noise floor (the ``ONSET_FLOOR_PERCENTILE``-th percentile frame
    RMS) and no lower than ``ONSET_REL_PEAK_DB`` relative to its loudest frame; 0 when no frame qualifies."""
    n = 1 + max(0, (samples.size - ONSET_FRAME) // ONSET_HOP)
    energy = np.concatenate([[0.0], np.cumsum(samples.astype(np.float64) ** 2)])
    idx = np.arange(n) * ONSET_HOP
    rms = np.sqrt(np.maximum(energy[np.minimum(idx + ONSET_FRAME, samples.size)] - energy[idx], 0) / ONSET_FRAME)
    threshold = max(np.percentile(rms, ONSET_FLOOR_PERCENTILE) * 10 ** (ONSET_ABOVE_FLOOR_DB / 20),
                    rms.max() * 10 ** (ONSET_REL_PEAK_DB / 20))
    run = np.convolve(rms >= threshold, np.ones(ONSET_RUN), "valid") >= ONSET_RUN
    return round(int(np.argmax(run)) * ONSET_HOP / SAMPLE_RATE, 3) if run.any() else 0.0


def clip_name(text: str, aside: bool = False, voice: str | None = None) -> str:
    """File name of the clip of a line."""
    return (hashlib.sha1(text.encode("utf-8")).hexdigest() + (".aside" if aside else "")
            + (f".bg_{voice}" if voice else "") + ".wav")


@dataclass(frozen=True)
class ClipPiece:
    """One WAV of a clip. ``onset`` / ``end`` are the voiced span in samples from the WAV start; ``offset_s``
    is where the WAV starts inside the clip and ``pause_after_s`` the silence that follows it."""

    samples: np.ndarray
    onset: int
    end: int
    offset_s: float = 0.0
    pause_after_s: float = 0.0


@dataclass(frozen=True)
class UserClip:
    """What the simulator hands to the voice link for one utterance.

    ``duration_s`` is how long the utterance lasts (a human take ends with its voice; the tail of its WAV is
    still played). ``onset_s`` is the time from the clip's start to the voice. ``segment_ends`` are the ends of
    the segments of a block spoken with pauses, in seconds from the clip's start. ``file`` / ``sha256`` identify
    the WAV of a single-piece clip.
    """

    utt_id: str
    pieces: tuple[ClipPiece, ...]
    duration_s: float
    onset_s: float
    segment_ends: tuple[float, ...] | None = None
    chained: bool = False  # pieces follow each other: each starts where the previous one and its pause end
    background: bool = False  # speech of another source than the user
    file: str | None = None
    sha256: str | None = None

    def placements(self, start_s: float) -> list[tuple[int, ClipPiece]]:
        """``(start sample, piece)`` for the clip starting at ``start_s`` on a 16 kHz track."""
        if not self.chained:
            return [(int(round((start_s + piece.offset_s) * SAMPLE_RATE)), piece) for piece in self.pieces]
        out, t = [], start_s
        for i, piece in enumerate(self.pieces):
            out.append((int(round(t * SAMPLE_RATE)), piece))
            t += piece.samples.size / SAMPLE_RATE + (piece.pause_after_s if i < len(self.pieces) - 1 else 0.0)
        return out


class ClipLibrary:
    """The clips of one voice, with the timing facts the simulator schedules by.

    ``opening_texts`` are the lines of the trial's opening; their RMS is the speech reference that background
    speech is scaled against.
    """

    def __init__(self, directory: str | os.PathLike[str], opening_texts: Sequence[str]):
        self.directory = os.fspath(directory)
        self._samples: dict[str, np.ndarray] = {}
        self._onsets: dict[str, float] = {}
        self.manifest = self._read_manifest()
        self.human = self.manifest.get("source") == "human"
        self.spans = self._voice_spans() if self.human else {}
        reference = np.concatenate([self.load(text, "opening") for text in opening_texts])
        self.speech_rms = float(np.sqrt(np.mean(reference ** 2)))

    def _read_manifest(self) -> Mapping:
        try:
            with open(os.path.join(self.directory, "manifest.json")) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def _voice_spans(self) -> dict[str, tuple[float, float]]:
        with open(os.path.join(self.directory, "manifest.jsonl")) as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        return {os.path.basename(r["file"]): (r["voice_onset_s"], r["voice_offset_s"]) for r in rows
                if "voice_onset_s" in r}

    def describe(self) -> dict:
        """Facts about the library for the trial's ``meta.json``."""
        out = {"audio_dir": self.directory, "speech_rms": round(self.speech_rms, 5), "onset_rule": ONSET_RULE,
               "background_rel_db": BACKGROUND_REL_DB, "source": "human" if self.human else "synthetic",
               "reference_sha256": self.manifest.get("user_ref_sha256")}
        if self.human:
            out["complete"] = self.manifest.get("complete") is True
        return out

    def path(self, text: str, event_type: str, voice: str | None = None) -> str:
        """``voice``: a background source; None is the user."""
        return os.path.join(self.directory, clip_name(text, event_type in ASIDE_EVENT_TYPES, voice))

    def load(self, text: str, event_type: str, voice: str | None = None) -> np.ndarray:
        path = self.path(text, event_type, voice)
        if path not in self._samples:
            if not os.path.exists(path):
                raise FileNotFoundError(f"no clip for {text[:40]!r} ({event_type}{f', {voice}' if voice else ''}) "
                                        f"in {self.directory}")
            samples = read_wav(path)
            if voice:
                samples = (samples * self.speech_rms * 10 ** (BACKGROUND_REL_DB / 20)
                           / np.sqrt(np.mean(samples ** 2))).astype(np.float32)
            self._samples[path] = samples
        return self._samples[path]

    def _span(self, text: str, event_type: str, voice: str | None = None) -> tuple[float, float] | None:
        return self.spans.get(os.path.basename(self.path(text, event_type, voice)))

    def duration(self, text: str, event_type: str, voice: str | None = None) -> float:
        """Seconds the utterance lasts: its WAV, or a human take's voice offset."""
        span = self._span(text, event_type, voice)
        return round(span[1], 3) if span else round(self.load(text, event_type, voice).size / SAMPLE_RATE, 3)

    def onset(self, text: str, event_type: str, voice: str | None = None) -> float:
        """Seconds from the start of the clip to its voice."""
        path = self.path(text, event_type, voice)
        if path not in self._onsets:
            span = self._span(text, event_type, voice)
            self._onsets[path] = span[0] if span else leading_silence(self.load(text, event_type, voice))
        return self._onsets[path]

    def _voice_end(self, text: str, event_type: str, voice: str | None = None) -> int:
        span = self._span(text, event_type, voice)
        return int(round(span[1] * SAMPLE_RATE)) if span else self.load(text, event_type, voice).size

    def _voiced(self, text: str, event_type: str) -> tuple[float, float]:
        return self._span(text, event_type) or (self.onset(text, event_type),
                                                self.load(text, event_type).size / SAMPLE_RATE)

    def _piece(self, text: str, event_type: str, voice: str | None = None, **where: float) -> ClipPiece:
        return ClipPiece(self.load(text, event_type, voice), int(round(self.onset(text, event_type, voice) * SAMPLE_RATE)),
                         self._voice_end(text, event_type, voice), **where)

    def clip(self, utt_id: str, text: str, event_type: str, voice: str | None = None) -> UserClip:
        """The clip of a single line."""
        path = self.path(text, event_type, voice)
        piece = self._piece(text, event_type, voice)
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        return UserClip(utt_id, (piece,), self.duration(text, event_type, voice), self.onset(text, event_type, voice),
                        background=voice is not None, file=os.path.basename(path), sha256=digest)

    def _segment_starts(self, segments: Sequence[Mapping], event_type: str) -> list[float]:
        """Start of each segment's WAV when voice spans are annotated: the next voice starts ``pause_after``
        after this voice ends, whatever silence the takes carry."""
        out, t = [], 0.0
        for i, seg in enumerate(segments):
            out.append(t)
            if i < len(segments) - 1:
                t += (self._voiced(seg["text"], event_type)[1] + seg["pause_after"]
                      - self._voiced(segments[i + 1]["text"], event_type)[0])
        return out

    def segment_ends(self, segments: Sequence[Mapping], event_type: str) -> list[float]:
        """End of each segment of a block, in seconds from the block's start."""
        if self.spans:
            return [round(t + self._voiced(seg["text"], event_type)[1], 3)
                    for t, seg in zip(self._segment_starts(segments, event_type), segments)]
        ends, t = [], 0.0
        for i, seg in enumerate(segments):
            t += self.load(seg["text"], event_type).size / SAMPLE_RATE
            ends.append(round(t, 3))
            if i < len(segments) - 1:
                t += seg["pause_after"]
        return ends

    def block(self, utt_id: str, segments: Sequence[Mapping], event_type: str) -> UserClip:
        """The clip of a block of segments spoken one after another with their pauses."""
        ends = self.segment_ends(segments, event_type)
        onset = self.onset(segments[0]["text"], event_type)
        if self.spans:
            pieces = tuple(self._piece(seg["text"], event_type, offset_s=t)
                           for t, seg in zip(self._segment_starts(segments, event_type), segments))
            return UserClip(utt_id, pieces, ends[-1], onset, tuple(ends))
        pieces = tuple(ClipPiece(samples := self.load(seg["text"], event_type),
                                 int(round(self.onset(seg["text"], event_type) * SAMPLE_RATE)), samples.size,
                                 pause_after_s=seg["pause_after"]) for seg in segments)
        return UserClip(utt_id, pieces, ends[-1], onset, tuple(ends), chained=True)
