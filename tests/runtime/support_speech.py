"""Scripted chat, recognition and synthesis servers for the tests of the cascaded sessions. All texts are
invented."""
from __future__ import annotations

import asyncio
import base64
import json

import numpy as np
from aiohttp import web

TTS_S_PER_CHAR = 0.05
TTS_RATE = 24000
MODEL = "fake-llm"


def energy(window) -> float:
    """Speech probability of a window by its RMS: stands in for the Silero model."""
    return 1.0 if np.sqrt(np.mean(np.asarray(window, np.float32) ** 2)) > 0.01 else 0.0


def call(call_id, name, args):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}


def say(content, *calls):
    return {"role": "assistant", "content": content, "tool_calls": list(calls)}


class SpeechServers:
    """One application for the three servers. ``llm(n, body)`` answers the n-th chat request with
    ``(delay, message)`` or ``(delay, status, body)``; the recogniser returns ``asr_texts`` in order; the
    synthesiser returns silence of ``TTS_S_PER_CHAR`` per character."""

    def __init__(self, llm, asr_texts=(), *, tts_delay=0.02, asr_status=200, models=(MODEL,)):
        self.llm, self.asr_texts, self.tts_delay, self.asr_status = llm, list(asr_texts), tts_delay, asr_status
        self.model_ids = list(models)
        self.chats, self.asr, self.tts, self.cancels, self.headers = [], [], [], [], []
        self._cancelled: list[str] = []

    async def models(self, request):
        self.headers.append(dict(request.headers))
        return web.json_response({"data": [{"id": m, "max_model_len": 32768} for m in self.model_ids]})

    async def chat(self, request):
        body = await request.json()
        self.headers.append(dict(request.headers))
        self.chats.append(body)
        answer = self.llm(len(self.chats), body)
        await asyncio.sleep(answer[0])
        if len(answer) == 3:
            return web.json_response(answer[2], status=answer[1])
        return web.json_response({"choices": [{"message": answer[1], "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    async def info(self, request):
        return web.json_response({"asr": {"model": "fake-asr"}, "tts": {"model": "fake-tts", "voice_ref": "ref.wav"}})

    async def recognise(self, request):
        body = await request.json()
        self.asr.append({**body, "samples": len(base64.b64decode(body["audio_b64"])) // 2})
        if self.asr_status != 200:
            return web.json_response({"error": "scripted " + "QUJD" * 20}, status=self.asr_status)
        text = self.asr_texts.pop(0) if self.asr_texts else f"utterance {len(self.asr)}"
        return web.json_response({"text": text, "language": body["language"], "compute_s": 0.01, "queue_s": 0.0})

    async def synthesise(self, request):
        body = await request.json()
        self.tts.append(body)
        await asyncio.sleep(self.tts_delay)
        if body["group"] in self._cancelled:
            return web.json_response({"cancelled": True})
        n = int(len(body["text"]) * TTS_S_PER_CHAR * TTS_RATE)
        return web.json_response({"audio_b64": base64.b64encode(b"\x00\x00" * n).decode(), "sample_rate": TTS_RATE,
                                  "duration_s": n / TTS_RATE, "compute_s": self.tts_delay, "queue_s": 0.0})

    async def cancel(self, request):
        group = (await request.json())["group"]
        self._cancelled.append(group)
        self.cancels.append(group)
        return web.json_response({"group": group, "running": True})


async def serve_speech(servers: SpeechServers):
    """Start the servers on a loopback port; returns ``(base URL, cleanup coroutine function)``."""
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_post("/tts/cancel", servers.cancel)
    app.router.add_get("/v1/models", servers.models)
    app.router.add_post("/v1/chat/completions", servers.chat)
    app.router.add_get("/info", servers.info)
    app.router.add_post("/asr", servers.recognise)
    app.router.add_post("/tts", servers.synthesise)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", runner.cleanup


def tone(seconds: float, rate: int = 16000) -> bytes:
    """PCM16 of a tone the energy detector hears."""
    t = np.arange(int(seconds * rate)) / rate
    return (0.3 * np.sin(2 * np.pi * 300 * t) * 32767).astype("<i2").tobytes()


def silence(seconds: float, rate: int = 16000) -> bytes:
    return b"\x00\x00" * int(seconds * rate)
