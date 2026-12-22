"""Sample-rate conversion of the user audio track."""
from __future__ import annotations

from typing import Callable

import numpy as np

Fetch = Callable[[int, int], np.ndarray]  # samples [a, b) at the source rate; a may be negative

# 16 kHz -> 24 kHz: zero-stuff to 48 kHz, low-pass at 7.2 kHz with a Hann-windowed sinc (gain 3), keep every
# second sample.
SINC_HALF_TAPS = 96
_SINC_CUTOFF = 0.15  # of the 48 kHz sampling rate
_FIR = (3 * 2 * _SINC_CUTOFF * np.sinc(2 * _SINC_CUTOFF * np.arange(-SINC_HALF_TAPS, SINC_HALF_TAPS + 1))
        * np.hanning(2 * SINC_HALF_TAPS + 3)[1:-1])


def sinc_16k_to_24k(fetch: Fetch, m0: int, m1: int) -> np.ndarray:
    """24 kHz samples ``[m0, m1)`` of a 16 kHz signal, clipped to [-1, 1].

    The filter reads its context beyond the window through ``fetch``, so windows computed separately join
    exactly.
    """
    k0, k1 = (2 * m0 - SINC_HALF_TAPS) // 3 - 1, (2 * (m1 - 1) + SINC_HALF_TAPS) // 3 + 2
    x48 = np.zeros(3 * (k1 - k0))
    x48[::3] = fetch(k0, k1)
    y = np.convolve(x48, _FIR)  # y[j] is the filtered 48 kHz sample 3 * k0 + j - SINC_HALF_TAPS
    return np.clip(y[2 * np.arange(m0, m1) - 3 * k0 + SINC_HALF_TAPS], -1.0, 1.0)


def resample(fetch: Fetch, source_rate: int, target_rate: int, m0: int, m1: int) -> np.ndarray:
    """Samples ``[m0, m1)`` at ``target_rate`` of a signal available at ``source_rate``."""
    if source_rate == target_rate:
        return np.clip(fetch(m0, m1), -1.0, 1.0)
    if (source_rate, target_rate) == (16000, 24000):
        return sinc_16k_to_24k(fetch, m0, m1)
    raise ValueError(f"no resampler from {source_rate} Hz to {target_rate} Hz")
