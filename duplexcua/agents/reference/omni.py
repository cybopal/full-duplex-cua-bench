"""Audio-in voice agent: the cascaded pipeline with the user's speech given to the model as audio.

Everything is :mod:`duplexcua.agents.reference.cascade` (client-side turn detection, interruption, tools, observation
folding, background speech synthesis) except the user turn: at the end of a turn its audio is appended to the
conversation as one user message with an audio content part, for every turn, and a response follows at once.
The speech recogniser is used only as a diagnostic, after the message is in the context: its transcripts are
recorded and never reach the model, and a failed diagnostic request does not fail the trial.

The chat server must accept as many audio parts per request as a trial has user turns. Chat-format special
tokens that a server leaves in a reply (``<|im_start|>assistant`` and the like) are removed before the reply is
spoken or kept.

Model profile fields: those of the cascade, plus ``audio_format``: ``audio_url`` (default; a ``data:`` URL in an
``audio_url`` part) or ``input_audio`` (base64 WAV in an ``input_audio`` part). ``enable_thinking`` is not sent
unless the profile sets it. See ``docs/protocols/omni.md``.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import wave
from dataclasses import replace
from typing import Any, Mapping

from ...api import FrameLog, InputCommitted, InputTranscript, Notice, PlaybackProbe, SessionError
from . import cascade
from .cascade import SAMPLE_RATE, CascadeSession
from .speech.clients import HTTPError

PROTOCOL = "omni"
AUDIO_FORMATS = ("audio_url", "input_audio")
DEFAULT_AUDIO_FORMAT = "audio_url"
REDACTED = "<audio redacted>"
ERROR_CHARS = 300
_AUDIO = re.compile(r"data:audio/[^;,\s\"']*;base64,(?:[A-Za-z0-9+/=]|\\/)*|(?:[A-Za-z0-9+/]|\\/){64,}={0,2}")
_SPECIAL_TOKENS = re.compile(r"<\|im_start\|>(?:system|user|assistant)?[ \t]*\n?|<\|[a-z_]+\|>")
INFO = replace(cascade.INFO, protocol=PROTOCOL)


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    cascade.validate_profile(profile, protocol=PROTOCOL, extra_fields=frozenset({"audio_format"}))
    if profile.get("audio_format", DEFAULT_AUDIO_FORMAT) not in AUDIO_FORMATS:
        raise ValueError(f"audio_format must be one of {', '.join(AUDIO_FORMATS)}")


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "OmniSession":
    """The session for a model profile."""
    return OmniSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def redact(text: str) -> str:
    """``text`` with every audio data URL and every long run of base64 characters replaced."""
    return _AUDIO.sub(REDACTED, text)


def clean_content(text: str | None) -> str | None:
    """A reply without chat-format special tokens, stripped; None stays None."""
    return None if text is None else _SPECIAL_TOKENS.sub("", text).strip()


def wav_bytes(pcm: bytes) -> bytes:
    """PCM16 mono input audio as a WAV file."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return buffer.getvalue()


class OmniSession(CascadeSession):
    """A cascaded session whose model hears the user (module docstring)."""

    info = INFO
    enable_thinking_default = None

    def __init__(self, profile: Mapping[str, Any], **options: Any):
        super().__init__(profile, **options)
        self.audio_format = profile.get("audio_format", DEFAULT_AUDIO_FORMAT)
        self._turn_audio_wav: dict[str, bytes] = {}  # input item id -> WAV of the turn
        self._diagnostic_lock = asyncio.Lock()

    def scrub(self, text: str) -> str:
        return redact(super().scrub(text))

    async def _commit_turn(self, segment: Mapping[str, Any], end: int, audio: bytes) -> int:
        """The turn's audio as a user message, also when nothing would be transcribed."""
        item_id = segment["item_id"]
        self._turn_audio_wav[item_id] = wav_bytes(audio)
        placeholders = self._placeholders()
        self._history.append({"role": "user", "content": [{"type": "audio", "item_id": item_id}]})
        self._emit(InputCommitted(self._clock(), item_id=item_id, start_ms=segment["start"] * 1000 // SAMPLE_RATE,
                                  end_ms=end * 1000 // SAMPLE_RATE,
                                  extra={"audio_s": round(len(audio) / 2 / SAMPLE_RATE, 3),
                                         "placeholders": placeholders}))
        return placeholders

    def _after_commit(self, segment: Mapping[str, Any], end: int, audio: bytes, placeholders: int) -> None:
        self._spawn(self._diagnose(segment, end, audio, placeholders))

    async def _diagnose(self, segment: Mapping[str, Any], end: int, audio: bytes, placeholders: int) -> None:
        """The recogniser's transcript of a turn, recorded only."""
        async with self._diagnostic_lock:
            try:
                row = await self._transcribe(segment, end, audio)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # diagnostic only: never fails the trial
                self._emit(Notice(self._clock(), name="asr_diagnostic_error", data={
                    "item_id": segment["item_id"], "error": redact(f"{type(exc).__name__}: {exc}")[:ERROR_CHARS]}))
                return
            self._emit(InputTranscript(self._clock(), item_id=segment["item_id"], text=row["text"], final=True,
                                       start_ms=row["audio_start_ms"], end_ms=row["audio_end_ms"],
                                       extra={**row["extra"], "placeholders": placeholders, "diagnostic": True}))

    def _audio_part(self, item_id: str) -> dict[str, Any]:
        data = base64.b64encode(self._turn_audio_wav[item_id]).decode()
        if self.audio_format == "input_audio":
            return {"type": "input_audio", "input_audio": {"data": data, "format": "wav"}}
        return {"type": "audio_url", "audio_url": {"url": "data:audio/wav;base64," + data}}

    def request_messages(self) -> list[dict[str, Any]]:
        out = super().request_messages()
        for i, message in enumerate(out):
            if isinstance(message["content"], list):
                out[i] = {**message, "content": [self._audio_part(part["item_id"]) if part.get("type") == "audio"
                                                 else part for part in message["content"]]}
        return out

    async def _complete(self) -> dict[str, Any]:
        try:
            answer = await super()._complete()
        except HTTPError as exc:
            raise HTTPError(redact(str(exc)), exc.status) from None
        except SessionError as exc:
            exc.args = (redact(str(exc)),)
            raise
        content = clean_content(answer["content"])
        if content != (answer["content"].strip() if answer["content"] is not None else None):
            self._emit(Notice(self._clock(), name="special_tokens_cleaned", data={}))
        return {**answer, "content": content}
