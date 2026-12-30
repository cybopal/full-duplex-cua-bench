# `gemini_live`: Gemini Live

Session: `duplexcua.agents.realtime.gemini` (`GeminiLiveSession`). This page says what a server must implement
to be evaluated through it: the `BidiGenerateContent` WebSocket protocol, as far as the session uses it.

## Profile and connection

```json
{"protocol": "gemini_live", "model": "gemini-4-live"}
```

Optional: `endpoint` (default
`wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent`;
another host is used with a warning), `output_voice` (default `Aoede`), `page` (`client_content` or
`system_instruction`), `api_key_env`, `auth_header`, `auth_format`, `headers`. The key is read from `GEMINI_API_KEY` (or from the variable the profile names with `api_key_env`) and sent
bare in `x-goog-api-key` unless the profile says otherwise.

The client connects with permessage-deflate and a 20 s ping interval. The handshake must not redirect and must
complete within 10 s; setup has another 10 s. Frames are JSON objects, in text or binary frames.

## Setup

The first client frame:

```json
{"setup": {"model": "models/<model>",
           "generationConfig": {"responseModalities": ["AUDIO"],
                                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}}}},
           "tools": [{"functionDeclarations": [{"name": "...", "description": "...", "parameters": {}}]}],
           "systemInstruction": {"parts": [{"text": "..."}]},
           "inputAudioTranscription": {}, "outputAudioTranscription": {},
           "realtimeInputConfig": {"automaticActivityDetection": {"disabled": false}}}}
```

Tool parameters are JSON Schema without `$schema` and `additionalProperties` and with upper-case type names
(`OBJECT`, `STRING`, ...); a tool without properties has no `parameters`. The server answers
`{"setupComplete": {}}`.

The start observation follows as
`{"clientContent": {"turns": [{"role": "user", "parts": [{"text": "..."}]}], "turnComplete": false}}`
(`page` = `client_content`), or is appended to the system instruction (`page` = `system_instruction`). The
model must not answer it.

## Audio in

`{"realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": "<base64>"}}}`: 20 ms of PCM16 mono
per frame, in real time, from the start of the trial to its end, silence included.

The server detects the user's speech itself and reports it:

```json
{"voiceActivity": {"type": "ACTIVITY_START", "audioOffset": "0.560s"}}
{"voiceActivity": {"type": "ACTIVITY_END", "audioOffset": "8s"}}
```

`audioOffset` is the position in the input stream. The benchmark counts a user utterance as received at an
`ACTIVITY_END` whose offset lies after the offset of its `ACTIVITY_START`; a start without an offset opens no
segment. `serverContent.inputTranscription.text` is recorded and not used.

## Model turns

There are no response ids. A turn begins with the first of: a `serverContent.modelTurn.parts[]` entry,
`serverContent.outputTranscription.text`, or a `toolCall`. It ends with `serverContent.turnComplete`, which
carries the turn's `usageMetadata` (`totalTokenCount` is required for the usage to count as complete).
`generationComplete` is ignored.

Audio: `{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "<base64>"}}` (or `audio/pcm`), PCM16 mono
at 24 kHz. Any other format, undecodable data or an odd number of bytes is a provider failure. Audio may arrive
faster than real time; the benchmark plays it at real time.

Transcript: the `outputTranscription.text` fragments of a turn, concatenated, are its transcript.

On macOS the audio of a turn is one playback item named after the turn, and its transcript is the turn's.

## Interruption

The server decides. `{"serverContent": {"interrupted": true}}` means it cut the turn in progress: the
benchmark stops playback at once, discards audio of that turn that arrives later, and does not issue tool
calls that arrive for it afterwards. The turn ends as cancelled at its `turnComplete`, or at the next
`ACTIVITY_END` if that comes first. The start of user speech alone does not stop playback. The client sends
nothing on an interruption, and nothing in the model's context is edited.

## Tool calls

```json
{"toolCall": {"functionCalls": [{"id": "call_1", "name": "browser_click", "args": {"target": "e7"}}]}}
```

The calls of one frame are a batch. They are executed in order and answered together, when every call of the
batch has a result:

```json
{"toolResponse": {"functionResponses": [{"id": "call_1", "name": "browser_click", "response": {"text": "..."}}]}}
```

The model continues by itself; there is no request to continue. A tool result carries the page state as text;
earlier results stay in the model's context unchanged.

**The context only grows.** The protocol has no message that deletes or replaces an earlier turn, so every tool result, with its page state, stays in the context. This differs from `openai_realtime` and `grok`, where only the newest page state is kept. In long trials the context reaches the model's limit; the service then drops the oldest content without a notice, and the user's first spoken request can be among it. macOS trials are the more exposed, because their page states are larger. The benchmark does not work around it: the behaviour is the service's own, and the published results include it.

The growth also sets the cost. Every model turn is billed for the whole context it reads, and a trial has tens of turns, so one trial can use several million input tokens although it lasts two minutes. In five macOS trials run for this version, a trial used between one and eight million input tokens. Run a few items and read your provider's usage before you start a full suite.

`{"toolCallCancellation": {"ids": ["call_1"]}}` withdraws calls: one that has not started is not executed, the
result of one that is running is not returned, and the rest of the batch is answered without them.

A call whose `id` or `name` is missing or whose `args` is not an object is malformed. If it has a usable,
unused id and a name it is answered with an error text, and three such calls in a row end the trial as
`error`; otherwise the trial ends as `error` at once.

## Errors and close

`{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "...", "details": [...]}}` and a close by
the server end the trial without a result. `details[].reason` and `details[].violations[].quotaId` are read
first: a permanent reason (`API_KEY_INVALID`, `PERMISSION_DENIED`, `BILLING_DISABLED`, ...) or a per-day quota
stops the run; `RATE_LIMIT_EXCEEDED` or a per-minute quota is a rate limit; then `status` and `code` (401 and
403 stop the run, 429 and `RESOURCE_EXHAUSTED` are rate limits).

At the end of a trial the client sends a close frame with code 1000 and reads until the server's close reply
(at most 2 s), so that a last `turnComplete` with usage is still counted.
