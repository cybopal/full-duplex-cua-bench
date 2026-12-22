"""The user audio track: clips placed at absolute positions on the trial clock and summed."""
from __future__ import annotations

import numpy as np

from .clips import SAMPLE_RATE, UserClip


class TimelineTrack:
    """A 16 kHz track on which clips are placed when they start. Positions are samples since the trial clock's
    zero. ``noise`` is an optional noise floor that starts at sample 0."""

    sample_rate = SAMPLE_RATE

    def __init__(self, noise: np.ndarray | None = None):
        self.noise = noise
        # (start sample, samples, utt_id, voice onset, voice end): onset and end in samples from the start
        self.placed: list[tuple[int, np.ndarray, str, int, int]] = []

    def place(self, clip: UserClip, start_s: float) -> None:
        """Put ``clip`` on the track with its first sample at ``start_s``."""
        for start, piece in clip.placements(start_s):
            self.placed.append((start, piece.samples, clip.utt_id, piece.onset, piece.end))

    def samples(self, a: int, b: int) -> np.ndarray:
        """Samples ``[a, b)`` of the track (``a`` may be negative): every placed clip, plus the noise."""
        out = np.zeros(b - a)
        for start, samples, *_ in list(self.placed):
            lo, hi = max(a, start), min(b, start + samples.size)
            if lo < hi:
                out[lo - a:hi - a] += samples[lo - start:hi - start]
        if self.noise is not None:
            lo, hi = max(a, 0), min(b, self.noise.size)
            if lo < hi:
                out[lo - a:hi - a] += self.noise[lo:hi]
        return out

    def voices_in(self, a: int, b: int) -> list[str]:
        """Utterances with voice in samples ``[a, b)``, in placing order. A clip counts from its voice onset to
        its voice end; leading room noise and the tail of a human take do not."""
        return list(dict.fromkeys(utt_id for start, _, utt_id, onset, end in list(self.placed)
                                  if start + onset < b and start + end > a))
