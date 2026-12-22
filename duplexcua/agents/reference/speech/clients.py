"""HTTP clients of a cascaded voice pipeline: a chat-completions server, a speech recogniser and a synthesiser.

The speech servers speak a small JSON contract (``GET /info``, ``POST /asr``, ``POST /tts``,
``POST /tts/cancel``; see ``docs/protocols/cascade.md``). Every request and its answer pass through the frame
log. No request is retried: a retry would change the timing of a trial.
"""
from __future__ import annotations

import base64
import json
from typing import Any, Callable, Mapping

from ....api import FrameLog, SessionError
from ...base import NoFrameLog

HTTP_TIMEOUT_S = 600.0
ERROR_BODY_CHARS = 300
QUOTA_STATUSES = (401, 403)


class HTTPError(SessionError):
    """A server answered with a status other than 200. An infrastructure failure, except where the caller
    reads ``status`` (a chat request refused with 400)."""

    def __init__(self, message: str, status: int):
        super().__init__(message, "quota" if status in QUOTA_STATUSES else "infra", where="response", status=status)


class JsonHttp:
    """JSON over HTTP with the failure classes of a trial: a redirect, a refused credential, a status other
    than 200 or a broken connection raise :class:`~duplexcua.api.SessionError`.

    ``http`` is a factory of the client session (an ``aiohttp.ClientSession`` or an object with the same
    ``request`` / ``close``); tests and replays inject their own. ``scrub`` removes secrets from error texts and
    from the answers.
    """

    def __init__(self, *, http: Callable[[], Any] | None = None, frame_log: FrameLog | None = None,
                 scrub: Callable[[str], str] | None = None):
        self._factory = http or self._default
        self._session: Any = None
        self.frame_log = frame_log or NoFrameLog()
        self.scrub: Callable[[str], str] = scrub or (lambda text: text)
        self.scrub_answers = scrub is not None

    @staticmethod
    def _default() -> Any:
        import aiohttp

        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_S))

    async def request(self, method: str, url: str, body: Mapping[str, Any] | None = None,
                      headers: Mapping[str, str] | None = None) -> Any:
        """The JSON answer of one request."""
        if self._session is None:
            self._session = self._factory()
        self.frame_log.write("send", {"method": method, "url": url, "body": body})
        options: dict[str, Any] = {"allow_redirects": False}
        if body is not None:
            options["json"] = body
        if headers:
            options["headers"] = dict(headers)
        try:
            async with self._session.request(method, url, **options) as response:
                status = response.status
                if 300 <= status < 400:
                    raise SessionError(f"{method} {url} redirected", "infra", where="response", status=status)
                if status in QUOTA_STATUSES:
                    raise HTTPError(f"{method} {url}: HTTP {status}", status)
                data = await response.json(content_type=None)
        except SessionError:
            raise
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(self.scrub(f"{method} {url}: {type(exc).__name__}: {exc}"), "infra",
                               where="response") from None
        if self.scrub_answers:
            data = json.loads(self.scrub(json.dumps(data, ensure_ascii=False)))
        self.frame_log.write("receive", {"method": method, "url": url, "status": status, "body": data})
        if status != 200:
            raise HTTPError(self.scrub(f"{method} {url}: HTTP {status}: {str(data)[:ERROR_BODY_CHARS]}"), status)
        return data

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


class SpeechClient:
    """The recogniser and the synthesiser (they may be one server)."""

    def __init__(self, http: JsonHttp, asr_url: str, tts_url: str):
        self.http, self.asr_url, self.tts_url = http, asr_url.rstrip("/"), tts_url.rstrip("/")

    async def info(self) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """``(recogniser description, synthesiser description)``."""
        asr = await self.http.request("GET", f"{self.asr_url}/info")
        tts = asr if self.tts_url == self.asr_url else await self.http.request("GET", f"{self.tts_url}/info")
        return asr, tts

    async def transcribe(self, pcm: bytes, sample_rate: int, language: str) -> Mapping[str, Any]:
        """``{"text", "language", "compute_s", "queue_s"}`` of PCM16 mono audio."""
        return await self.http.request("POST", f"{self.asr_url}/asr", {
            "audio_b64": base64.b64encode(pcm).decode(), "sample_rate": sample_rate, "language": language})

    async def synthesise(self, text: str, language: str, group: str) -> Mapping[str, Any]:
        """``{"audio_b64", "sample_rate", "duration_s", "compute_s", "queue_s"}``, or ``{"cancelled": true}``
        when ``group`` was cancelled."""
        return await self.http.request("POST", f"{self.tts_url}/tts", {"text": text, "language": language,
                                                                        "group": group})

    async def cancel(self, group: str) -> Mapping[str, Any]:
        """Stop the synthesis of ``group`` and skip its queued requests: ``{"group", "running"}``."""
        return await self.http.request("POST", f"{self.tts_url}/tts/cancel", {"group": group})


class ChatClient:
    """An OpenAI-compatible chat-completions server."""

    def __init__(self, http: JsonHttp, base_url: str, model: str, headers: Mapping[str, str] | None = None):
        self.http, self.base_url, self.model = http, base_url.rstrip("/"), model
        self.headers = dict(headers or {})

    async def models(self) -> list[Mapping[str, Any]]:
        """The models the server lists."""
        return (await self.http.request("GET", f"{self.base_url}/models", headers=self.headers)).get("data") or []

    async def complete(self, messages: list[Mapping[str, Any]], tools: list[Mapping[str, Any]],
                       sampling: Mapping[str, Any]) -> dict[str, Any]:
        """One completion: ``{"content", "calls": [{"id", "name", "arguments"}], "usage", "finish_reason"}``."""
        data = await self.http.request("POST", f"{self.base_url}/chat/completions", {
            "model": self.model, "messages": messages, "tools": tools, "tool_choice": "auto", **sampling},
            headers=self.headers)
        choice = data["choices"][0]
        message = choice["message"]
        return {"content": message.get("content"), "usage": data.get("usage"),
                "finish_reason": choice.get("finish_reason"),
                "calls": [{"id": c["id"], "name": c["function"]["name"], "arguments": c["function"]["arguments"]}
                          for c in message.get("tool_calls") or []]}


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError, json.JSONDecodeError))
