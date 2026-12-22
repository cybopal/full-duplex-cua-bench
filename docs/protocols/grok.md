# `grok`: Grok Voice

Session: `duplexcua.agents.realtime.grok` (`GrokSession`), built on the [`openai_realtime`](openai_realtime.md)
session. This page lists only what differs; everything else on that page applies.

## Profile and connection

```json
{"protocol": "grok", "model": "grok-voice-latest"}
```

Optional: `endpoint` (default `wss://api.x.ai/v1/realtime`; another host is used with a warning),
`output_voice` (default `Ara`), `page` (`user_item` or `instructions`), `api_key_env`, `auth_header`, `auth_format`,
`headers`. The key is read from `XAI_API_KEY` (or from the variable the profile names with `api_key_env`). The handshake must not redirect; HTTP 401, 402 and 403 stop the
run. Setup, including the confirmation of the start item, must finish within 30 s. Binary frames and frames
without a `type` are failures.

## Setup

`session.update` carries a flat session object:

```json
{"instructions": "...", "voice": "Ara",
 "turn_detection": {"type": "server_vad", "threshold": 0.85, "silence_duration_ms": 500, "prefix_padding_ms": 333},
 "input_audio_transcription": {},
 "audio": {"input": {"format": {"type": "audio/pcm", "rate": 24000}},
           "output": {"format": {"type": "audio/pcm", "rate": 24000}}},
 "tools": [{"type": "function", "name": "...", "description": "...", "parameters": {}}]}
```

`session.updated` must report `audio.input.transport` and `audio.output.transport` = `json`, PCM at 24000 Hz on
both sides, `turn_detection.type` = `server_vad`, and the tools with unchanged parameter schemas. The `model`
and `voice` it reports are recorded as the ones evaluated (the requested model may be an alias).

With `page` = `user_item` the start observation is created as a user message and the server's
`conversation.item.added` / `.created` for it is awaited; the id the server assigns is the one used later. With
`page` = `instructions` it is appended to the instructions and no item is created.

## Requests carry client event ids

`input_audio_buffer.append`, `conversation.item.create`, `conversation.item.delete`,
`conversation.item.truncate`, `response.cancel` and `response.create` carry `event_id` (`dcx_xN`,
`response.create`: `dcx_rcN`). An `error` event names the request it refuses by that id, in `error.event_id` or
at the top level.

| refused request | consequence |
|---|---|
| audio append, item creation | provider failure: the trial has no result |
| `response.create`, with a refusal code (`model_refusal`, `refusal`, `content_filter`) | the model's outcome: recorded, the trial goes on |
| `response.create`, any other reason | provider failure |
| truncate, delete, cancel | recorded, the trial goes on |
| no request identified | provider failure, unless the error names a tool or function problem, a truncation, a cancellation or a deletion |

Error objects are untyped. Codes, statuses and messages are matched for account problems (stop the run), rate
limits and server or session-limit problems (invalidate the trial). The same matching applies to
`status_details.error` of `response.done`, also when the response did not fail.

## Acknowledged history edits

Folding an older observation waits for the server at every step, at most 5 s each:

1. the earlier `function_call_output` must have been confirmed by `conversation.item.added` / `.created`
   carrying the server's item id;
2. `conversation.item.delete` of that id must be answered with `conversation.item.deleted`;
3. the folded copy (`previous_item_id` = the call item, id `<server id>f`) must be confirmed like 1.

An explicit refusal of step 2 or 3 is recorded (`x.grok.fold_failure`) and the conversation keeps the full
observation. No answer within the bound is a provider failure.

## Interruption

As in the reference protocol: truncate the playing item, delete the unplayed ones. The server may refuse
either; playback has stopped locally in any case. `response.audio.delta` is accepted as a name of
`response.output_audio.delta`.

## Tool calls

A completed `function_call` item without `call_id`, `name` or `id` is a malformed call: it is recorded and the
trial ends as `error`.

## Usage

`response.done` carries `usage` at the top level: `output_audio_seconds` (of that response) and
`billable_audio_seconds` (a running total of the session). There is no cost. A `response.done` without a
response id is counted as unattributed usage. After the trial the client keeps reading for up to 2 s to
collect the usage of a response it cancelled; a provider failure found then, or at any time after the outcome
was decided, still invalidates the trial.
