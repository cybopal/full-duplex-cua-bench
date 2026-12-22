"""Client-side voice activity detection for sessions that find the user's turns themselves.

:class:`StreamVAD` segments a 16 kHz stream from per-window speech probabilities; the probability function is
injected. :class:`SileroProbability` is the default one: the Silero VAD model run with onnxruntime (both are
optional dependencies, imported only when it is used).
"""
from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from typing import Callable

import numpy as np

Probability = Callable[[np.ndarray], float]  # one window of float32 samples -> probability of speech
SILERO_PACKAGE = "silero_vad"
SILERO_MODEL_FILE = os.path.join("data", "silero_vad.onnx")


@dataclass(frozen=True)
class VadParams:
    """Thresholds of the segmentation.

    Speech starts once ``min_speech_s`` of consecutive windows reach ``threshold`` and ends after
    ``min_silence_s`` of windows below ``neg_threshold``. ``prefix_pad_s`` is how much audio before the first
    speech window belongs to the turn; ``endpointing_s`` the shortest time between the end of speech and the end
    of the turn.
    """

    threshold: float = 0.5
    neg_threshold: float = 0.35
    min_speech_s: float = 0.05
    min_silence_s: float = 0.55
    prefix_pad_s: float = 0.5
    endpointing_s: float = 0.5
    window: int = 512
    sample_rate: int = 16000


class StreamVAD:
    """Speech segmentation of a stream.

    :meth:`feed` returns ``[(kind, sample)]``: ``("start", first sample of the first speech window of the run)``
    and ``("end", end sample of the last speech window)``. ``pos`` is the number of samples consumed into windows
    so far.
    """

    def __init__(self, probability: Probability, params: VadParams = VadParams()):
        self.probability, self.params = probability, params
        self.pos = 0
        self.speaking = False
        self._buffer = np.zeros(0, np.float32)
        self._run = self._silence = 0
        self._run_start: int | None = None
        self._last_end: int | None = None

    def feed(self, samples: np.ndarray) -> list[tuple[str, int]]:
        p, out = self.params, []
        self._buffer = np.concatenate([self._buffer, np.asarray(samples, np.float32)])
        while self._buffer.size >= p.window:
            frame, self._buffer = self._buffer[:p.window], self._buffer[p.window:]
            probability = float(self.probability(frame))
            speech = probability >= p.threshold or (self.speaking and probability >= p.neg_threshold)
            if not self.speaking:
                if speech:
                    self._run_start = self.pos if self._run == 0 else self._run_start
                    self._run += p.window
                    if self._run >= p.min_speech_s * p.sample_rate:
                        self.speaking, self._silence, self._last_end = True, 0, self.pos + p.window
                        out.append(("start", self._run_start))
                else:
                    self._run = 0
            elif speech:
                self._silence, self._last_end = 0, self.pos + p.window
            else:
                self._silence += p.window
                if self._silence >= p.min_silence_s * p.sample_rate:
                    self.speaking, self._run = False, 0
                    out.append(("end", self._last_end))
            self.pos += p.window
        return out


def silero_model_path() -> str:
    """The ONNX model file of the installed ``silero-vad`` package (the package itself is not imported)."""
    spec = importlib.util.find_spec(SILERO_PACKAGE)
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("silero-vad is not installed (pip install silero-vad onnxruntime)")
    return os.path.join(spec.submodule_search_locations[0], SILERO_MODEL_FILE)


class SileroProbability:
    """Silero VAD speech probability of one 512-sample window at 16 kHz. Stateful across calls: 64 samples of
    context before each window, and the model's recurrent state."""

    CONTEXT = 64
    SAMPLE_RATE = 16000

    def __init__(self, path: str | None = None):
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        self.path = path or silero_model_path()
        self._session = onnxruntime.InferenceSession(self.path, providers=["CPUExecutionProvider"],
                                                     sess_options=options)
        self._state = np.zeros((2, 1, 128), np.float32)
        self._context = np.zeros(self.CONTEXT, np.float32)
        self._rate = np.array(self.SAMPLE_RATE, dtype=np.int64)

    def __call__(self, window: np.ndarray) -> float:
        x = np.concatenate([self._context, window]).astype(np.float32)[None, :]
        out, self._state = self._session.run(None, {"input": x, "state": self._state, "sr": self._rate})
        self._context = x[0, -self.CONTEXT:]
        return float(out[0, 0])
